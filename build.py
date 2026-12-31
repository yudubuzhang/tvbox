#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tvbox-mine: 从多个上游成品合并出属于自己的 TVBox 4K 配置
产出:
  api.json    主单仓(以 niubihu1 门禁版为基底, 追加其他上游去重站点)
  duocang.json 多仓(App 内可切换各上游)
  status.md   构建状态报告
安全阀: 站点总数跌破上一版 80% 时保留上一版不覆盖
"""
import json, re, sys, time, hashlib
import urllib.request

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) tvbox-mine/1.0"
UPSTREAMS = [
    ("niubihu1", "https://raw.githubusercontent.com/niubihu1/tvbox/main/1.json", 100),
    ("ym-tvbox", "https://raw.githubusercontent.com/YiMing918/ym-tvbox/main/peter_tvbox_pro.json", 90),
    ("tvbox-sync", "https://raw.githubusercontent.com/jovian-zhibai/tvbox-sync-config/main/output/%E5%8D%95%E4%BB%93%E8%81%9A%E5%90%88.json", 80),
]
# 免登降级关键词: 命中则排到尾部(网盘扫码/登录类)
TAIL_WORDS = ["扫码", "登录", "登入", "阿里云盘", "夸克", "quark", "uc网盘", "网盘4k", "收藏箱"]
GHPROXY = "https://gh-proxy.org/"

def fetch(url, timeout=30, tries=2):
    last = None
    for u in [url, GHPROXY + url]:  # 直连失败自动走镜像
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
        except Exception as e:
            print(f"[WARN] parse fail: {e}")
            return None

def sig_of(s):
    return (str(s.get("type","")), str(s.get("api","")), str(s.get("ext","")), str(s.get("jar","")))

def is_tail(s):
    blob = (str(s.get("name","")) + str(s.get("key",""))).lower()
    return any(w.lower() in blob for w in TAIL_WORDS)

def main():
    reports, pools = [], []
    for name, url, prio in UPSTREAMS:
        d = parse_json(fetch(url))
        if d is None:
            reports.append(f"| {name} | ❌ 拉取/解析失败 | - |"); continue
        sites = d.get("sites") or []
        pools.append({"name": name, "prio": prio, "doc": d, "sites": sites})
        reports.append(f"| {name} | ✅ {len(sites)} 站 | prio {prio} |")
    if not pools:
        print("all upstream failed, abort"); sys.exit(1)

    base = max(pools, key=lambda p: p["prio"])  # niubihu1 优先
    main_doc = json.loads(json.dumps(base["doc"]))  # deep copy
    main_sites = main_doc.setdefault("sites", [])
    seen = {sig_of(s) for s in main_sites}
    seen_keys = {str(s.get("key","")) for s in main_sites}

    tail_add = []
    for p in sorted([x for x in pools if x is not base], key=lambda x: -x["prio"]):
        n = 0
        for s in p["sites"]:
            if not isinstance(s, dict):  # 容错: 跳过非站点条目
                continue
            sg = sig_of(s)
            if sg in seen: continue
            k = str(s.get("key",""))
            if not k or k in seen_keys:
                s["key"] = (k or p["name"]) + "_" + p["name"][:4] + "_" + hashlib.md5(sg[1].encode()).hexdigest()[:4]
            seen.add(sg); seen_keys.add(s["key"])
            (tail_add if is_tail(s) else main_sites).append(s)
            n += 1
        print(f"[{p['name']}] merged {n} new sites")
    main_sites.extend(tail_add)

    # 多仓: 自己的主仓 + 各上游原样(gh-proxy 镜像一列备用)
    duocang = {"urls": []}
    duocang["urls"].append({"url": "https://raw.githubusercontent.com/yudubuzhang/tvbox-mine/main/api.json", "name": "★我的主仓(合并)"})
    for _, url, _ in UPSTREAMS:
        duocang["urls"].append({"url": url, "name": "上游·" + url.split("/")[4]})
        duocang["urls"].append({"url": GHPROXY + url, "name": "上游镜像·" + url.split("/")[4]})

    # 安全阀
    try:
        prev = parse_json(fetch("https://raw.githubusercontent.com/yudubuzhang/tvbox-mine/main/api.json"))
        if prev and prev.get("sites") and len(main_sites) < 0.8 * len(prev["sites"]):
            print(f"[SAFETY] {len(main_sites)} < 80% of prev {len(prev['sites'])}, keep previous"); sys.exit(2)
    except Exception:
        pass

    out = json.dumps(main_doc, ensure_ascii=False, indent=1)
    open("api.json", "w", encoding="utf-8").write(out)
    json.dump(duocang, open("duocang.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    head = f"""# 构建状态\n\n最近构建: {time.strftime('%Y-%m-%d %H:%M UTC')}\n\n| 上游 | 状态 | 说明 |\n|---|---|---|\n"""
    open("status.md", "w", encoding="utf-8").write(head + "\n".join(reports) + f"\n\n**主仓站点总数: {len(main_sites)}**\n")
    print("OK total sites:", len(main_sites))

if __name__ == "__main__":
    main()
