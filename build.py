#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tvbox-mine: 多上游合并 + 真4K校验 + 分桶置顶
产出: api.json(主单仓) / duocang.json(多仓) / status.md / verify_cache.json(校验缓存,7天)
分桶顺序: ①实测真4K免登 ②4K标签免登 ③普通免登 ④夸克网盘 ⑤其他网盘
安全阀: 站点总数跌破上一版 80% 时保留上一版
"""
import json, re, sys, time, hashlib, shutil, subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) tvbox-mine/1.1"
UPSTREAMS = [
    ("niubihu1", "https://raw.githubusercontent.com/niubihu1/tvbox/main/1.json", 100),
    ("ym-tvbox", "https://raw.githubusercontent.com/YiMing918/ym-tvbox/main/peter_tvbox_pro.json", 90),
    ("tvbox-sync", "https://raw.githubusercontent.com/jovian-zhibai/tvbox-sync-config/main/output/%E5%8D%95%E4%BB%93%E8%81%9A%E5%90%88.json", 80),
]
GHPROXY = "https://gh-proxy.org/"
VERIFY_LIMIT = 60          # 每轮最多实测站点数
VERIFY_TTL = 7 * 86400     # 校验缓存 7 天
FFPROBE_TIMEOUT = 20

def fetch(url, timeout=30, tries=2):
    last = None
    for u in [url, GHPROXY + url]:
        for i in range(tries):
            try:
                req = urllib.request.Request(u, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return r.read()
            except Exception as e:
                last = e
                time.sleep(2)
    print(f"[WARN] fetch fail: {url} -> {last}")
    return None

def parse_json(raw):
    if not raw: return None
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except Exception:
        try:
            txt = raw.decode("utf-8", "ignore")
            txt = re.sub(r"^\s*//.*$", "", txt, flags=re.M)
            return json.loads(txt)
        except Exception:
            return None

def blob_of(s):
    return (str(s.get("name","")) + str(s.get("key",""))).lower()

def sig_of(s):
    return (str(s.get("type","")), str(s.get("api","")), str(s.get("ext","")), str(s.get("jar","")))

def is_pan(s):
    b = blob_of(s)
    return any(w in b for w in ["扫码","登录","登入","阿里云盘","夸克","quark","uc网盘","迅雷","网盘","收藏箱"])

def is_quark(s):
    b = blob_of(s)
    return "夸克" in b or "quark" in b

def has_4k_tag(s):
    return "4k" in blob_of(s)

# ---------- 真 4K 校验 ----------
CACHE_FILE = "verify_cache.json"

def load_cache():
    try:
        return json.load(open(CACHE_FILE, encoding="utf-8"))
    except Exception:
        return {}

def save_cache(c):
    try:
        json.dump(c, open(CACHE_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    except Exception as e:
        print("[WARN] cache save fail:", e)

def ffprobe_url(url):
    """返回 (verdict, width, bitrate) verdict: true4k/hd/low/unknown"""
    ff = shutil.which("ffprobe")
    if not ff:
        return ("unknown", 0, 0)
    try:
        out = subprocess.run(
            [ff, "-v", "error", "-timeout", "15000000", "-user_agent", UA,
             "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-show_entries", "format=bit_rate",
             "-of", "json", url],
            capture_output=True, timeout=FFPROBE_TIMEOUT)
        d = json.loads(out.stdout.decode("utf-8", "ignore") or "{}")
        vs = next((x for x in d.get("streams", []) if x.get("width")), None)
        w = int(vs.get("width", 0)) if vs else 0
        br = int(float(d.get("format", {}).get("bit_rate", 0) or 0))
        if w >= 3800: v = "true4k"
        elif w >= 1900: v = "hd"
        elif w > 0: v = "low"
        else: v = "unknown"
        return (v, w, br)
    except Exception:
        return ("unknown", 0, 0)

def probe_site(s):
    """采集类站: 取分类第一部片 -> 取播放地址 -> ffprobe 实测"""
    api = str(s.get("api","")).strip()
    if not api.lower().startswith("http"): return ("unknown", 0, 0)
    sep = "&" if "?" in api else "?"
    d = parse_json(fetch(api + sep + "ac=list"))
    lst = (d or {}).get("list") or []
    if not lst or not isinstance(lst[0], dict): return ("unknown", 0, 0)
    vid = lst[0].get("vod_id") or lst[0].get("id")
    if vid is None: return ("unknown", 0, 0)
    d2 = parse_json(fetch(api + sep + f"ac=detail&ids={vid}"))
    lst2 = (d2 or {}).get("list") or []
    if not lst2 or not isinstance(lst2[0], dict): return ("unknown", 0, 0)
    play = str(lst2[0].get("vod_play_url","") or "")
    first = play.split("$$$")[0].split("#")[0]
    url = first.split("$")[-1].strip()
    if not url.lower().startswith(("http","rtmp","rtsp")): return ("unknown", 0, 0)
    return ffprobe_url(url)

def verify_4k(sites):
    """对带4K标签且免登的采集类站实测; 返回 {sig_md5: verdict}; 缓存7天"""
    if shutil.which("ffprobe") is None:
        print("[VERIFY] ffprobe not found, skip")
        return {}
    cache = load_cache()
    now = time.time()
    cands = [s for s in sites if isinstance(s, dict) and has_4k_tag(s) and not is_pan(s)
             and str(s.get("type")) in ("0", "1")]
    cands = cands[:VERIFY_LIMIT]
    todo, result = [], {}
    for s in cands:
        k = hashlib.md5(str(sig_of(s)).encode()).hexdigest()
        c = cache.get(k)
        if c and now - c.get("ts", 0) < VERIFY_TTL and c.get("verdict") not in (None, "unknown"):
            result[k] = c["verdict"]
        else:
            todo.append((k, s))
    print(f"[VERIFY] 4K-tag collect-type sites: {len(cands)}, cached: {len(result)}, to probe: {len(todo)}")
    if todo:
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(probe_site, s): (k, s) for k, s in todo}
            for f in as_completed(futs):
                k, s = futs[f]
                v, w, br = f.result()
                result[k] = v
                cache[k] = {"verdict": v, "width": w, "bitrate": br, "ts": now,
                            "name": str(s.get("name", ""))[:30]}
                label = str(s.get('name', ''))[:20]
                detail = f"({w}px, {br//1000}kbps)" if w else ""
                print(f"  probe {label:22s} -> {v} {detail}")
        save_cache(cache)
    return result

# ---------- 分桶 ----------
def bucket_of(s, verified):
    k = hashlib.md5(str(sig_of(s)).encode()).hexdigest()
    v = verified.get(k)
    pan = is_pan(s)
    if v == "true4k" and not pan: return 1   # 实测真4K且免登
    if has_4k_tag(s) and not pan: return 2   # 4K标签免登(含未验证)
    if not pan: return 3                     # 普通免登
    if is_quark(s): return 4                 # 夸克网盘组
    return 5                                 # 其他网盘

def main():
    pools = []
    for name, url, prio in UPSTREAMS:
        d = parse_json(fetch(url))
        if d is None: continue
        pools.append({"name": name, "prio": prio, "doc": d, "sites": d.get("sites") or []})
    if not pools:
        print("all upstream failed, abort"); sys.exit(1)

    base = max(pools, key=lambda p: p["prio"])
    main_doc = json.loads(json.dumps(base["doc"]))
    main_sites = main_doc.setdefault("sites", [])
    seen = {sig_of(s) for s in main_sites if isinstance(s, dict)}
    seen_keys = {str(s.get("key","")) for s in main_sites if isinstance(s, dict)}

    all_add = []
    for p in sorted([x for x in pools if x is not base], key=lambda x: -x["prio"]):
        n = 0
        for s in p["sites"]:
            if not isinstance(s, dict): continue
            sg = sig_of(s)
            if sg in seen: continue
            k = str(s.get("key",""))
            if not k or k in seen_keys:
                s["key"] = (k or p["name"]) + "_" + hashlib.md5(sg[1].encode()).hexdigest()[:4]
            seen.add(sg); seen_keys.add(s["key"])
            all_add.append(s); n += 1
        print(f"[{p['name']}] merged {n} new sites")

    # 0) Checker 实测白名单 (安卓真机连通性验证): 实测有效置顶, 未通过的降权
    checker_ok = set()
    try:
        ck = json.load(open("checker_result.json", encoding="utf-8-sig"))
        for s in ck.get("sites", []):
            if isinstance(s, dict):
                checker_ok.add((str(s.get("type")), str(s.get("api")), str(s.get("ext", ""))))
        print(f"[CHECKER] 实测有效站: {len(checker_ok)}")
    except Exception as e:
        print("[CHECKER] result not available:", e)

    # 1) 真4K校验 -> 2)+3) 分桶排序与夸克分组
    verified = verify_4k(all_add)
    # CMS 实测画质白名单 (ffprobe 实测): hd 置顶, low 降权
    cms_hd, cms_low = set(), set()
    try:
        cq = json.load(open("cms_quality.json", encoding="utf-8"))
        for r in cq:
            if r.get("verdict") == "hd":
                cms_hd.add(re.match(r"(https?://[^/]+)", r["api"]).group(1))
            elif r.get("verdict") == "low":
                cms_low.add(re.match(r"(https?://[^/]+)", r["api"]).group(1))
        print(f"[CMS-Q] 实测hd域名 {len(cms_hd)}, low域名 {len(cms_low)}")
    except Exception as e:
        print("[CMS-Q] quality data not available:", e)
    buckets = {1: [], 2: [], 3: [], 4: [], 5: []}
    for s in all_add:
        buckets[bucket_of(s, verified)].append(s)
    # 桶3 内部: 实测hd的CMS站置顶, low殿后
    def cms_rank(s):
        a = re.match(r"(https?://[^/]+)", str(s.get("api", "")))
        dom = a.group(1) if a else ""
        if dom in cms_hd: return 0
        if dom in cms_low: return 2
        return 1
    buckets[3].sort(key=cms_rank)
    # 合并: base(底座) + 各桶按优先级
    ordered = main_sites + buckets[1] + buckets[2] + buckets[3] + buckets[4] + buckets[5]
    # Checker 实测重排: 安卓真机验证通过的站置顶, 判死/未测的保守保留在尾部
    if checker_ok:
        ok_part = [s for s in ordered
                   if (str(s.get("type")), str(s.get("api")), str(s.get("ext", ""))) in checker_ok]
        rest_part = [s for s in ordered
                     if (str(s.get("type")), str(s.get("api")), str(s.get("ext", ""))) not in checker_ok]
        ordered = ok_part + rest_part
        print(f"[CHECKER] 置顶实测可用 {len(ok_part)}, 其后 {len(rest_part)}")
    main_sites = ordered
    print(f"[SORT] 实测真4K免登:{len(buckets[1])} 4K标签免登:{len(buckets[2])} 普通免登:{len(buckets[3])} 夸克网盘:{len(buckets[4])} 其他网盘:{len(buckets[5])}")

    duocang = {"urls": [{"url": "https://raw.githubusercontent.com/yudubuzhang/tvbox/main/api.json", "name": "★我的主仓(合并)"}]}
    for _, url, _ in UPSTREAMS:
        duocang["urls"].append({"url": url, "name": "上游·" + url.split("/")[4]})
        duocang["urls"].append({"url": GHPROXY + url, "name": "上游镜像·" + url.split("/")[4]})

    # 安全阀
    try:
        prev = parse_json(fetch("https://raw.githubusercontent.com/yudubuzhang/tvbox/main/api.json"))
        if prev and prev.get("sites") and len(main_sites) < 0.8 * len(prev["sites"]):
            print(f"[SAFETY] {len(main_sites)} < 80% of prev {len(prev['sites'])}, keep previous"); sys.exit(2)
    except Exception:
        pass

    # 主地址 api.json = 精简版(电视在用); 全量版另存 api_full.json
    n_base = len(base["doc"].get("sites") or [])
    lite_sites = (main_sites[:n_base] + buckets[1] + buckets[2]
                  + buckets[3][:150] + buckets[4] + buckets[5][:10])
    main_doc["sites"] = main_sites
    lite_doc = json.loads(json.dumps(main_doc))
    lite_doc["sites"] = lite_sites
    json.dump(lite_doc, open("api.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump(main_doc, open("api_full.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    # Checker 兼容版: 去掉解析器不支持的 4 个顶层字段, 供模拟器端真机检测使用
    CHECKER_DROP = ("doh", "wallpaper", "logo", "danmaku")
    checker_doc = {k: v for k, v in main_doc.items() if k not in CHECKER_DROP}
    checker_doc["sites"] = main_sites
    json.dump(checker_doc, open("checker_api.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[LITE] api.json: {len(lite_sites)} sites | [FULL] api_full.json: {len(main_sites)} sites | [CHECKER] {len(checker_doc['sites'])} sites")
    json.dump(duocang, open("duocang.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    rows = "\n".join(f"| {p['name']} | ✅ {len(p['sites'])} 站 | prio {p['prio']} |" for p in pools)
    open("status.md", "w", encoding="utf-8").write(
        f"# 构建状态\n\n最近构建: {time.strftime('%Y-%m-%d %H:%M UTC')}\n\n"
        f"| 上游 | 状态 | 说明 |\n|---|---|---|\n{rows}\n\n"
        f"**主仓站点总数: {len(main_sites)}**\n\n"
        f"分桶: 真4K实测免登 {len(buckets[1])} | 4K标签免登 {len(buckets[2])} | 普通免登 {len(buckets[3])} | 夸克网盘 {len(buckets[4])} | 其他网盘 {len(buckets[5])}\n")
    print("OK total sites:", len(main_sites))

if __name__ == "__main__":
    main()
