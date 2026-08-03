#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
B站UP主投稿监控 —— 血狼破军
功能: 定时检查UP主最新投稿, 有新视频就输出一行消息 (供Hermes cron推送到微信)
用法: python bili_watch.py
      - 有新视频: 打印通知文本
      - 无新视频: 静默退出 (cron不会推送)
      - 首次运行: 只记录当前最新视频作为基线, 不推送
仅用Python标准库, 无需安装任何依赖。
"""

import urllib.request
import urllib.parse
import json
import time
import hashlib
import os

# ============ 配置区 (想加UP主就在这里加) ============
UP_NAME = "血狼破军"      # UP主昵称 (只用于显示)
UID = "267766441"          # UP主UID (B站空间地址里的数字)
# ====================================================

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

# WBI签名用的固定打乱表 (B站公开算法, 不用改)
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62,
    11, 36, 20, 34, 44, 52,
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://space.bilibili.com/" + UID,
}


def http_get(url, cookie=None, retries=3):
    """GET请求 + 简单重试。返回解析后的JSON。"""
    headers = dict(HEADERS)
    if cookie:
        headers["Cookie"] = cookie
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # 网络抖动就重试
            last_err = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"请求失败: {url} ({last_err})")


def get_buvid3():
    """获取匿名cookie buvid3 (B站反爬需要, 否则容易被-799限流)。"""
    d = http_get("https://api.bilibili.com/x/frontend/finger/spi")
    return d["data"]["b_3"]


def get_mixin_key():
    """从nav接口拿WBI签名钥匙 (img_key + sub_key)。"""
    d = http_get("https://api.bilibili.com/x/web-interface/nav")
    wbi = d["data"]["wbi_img"]
    img = wbi["img_url"].rsplit("/", 1)[1].split(".")[0]
    sub = wbi["sub_url"].rsplit("/", 1)[1].split(".")[0]
    return img + sub


def wbi_sign(params, mixin_key):
    """给请求参数加WBI签名 (wts + w_rid)。"""
    mixed = "".join(mixin_key[i] for i in MIXIN_KEY_ENC_TAB)
    params["wts"] = int(time.time())
    qs = urllib.parse.urlencode(dict(sorted(params.items())))
    params["w_rid"] = hashlib.md5((qs + mixed).encode()).hexdigest()
    return params


def latest_video():
    """获取UP主最新一条投稿。返回 {bvid, title, created, url} 或 None。

    B站风控很严(412/-352/-799): 失败时返回None而不是抛异常,
    这样cron下次(30分钟后)自动再试, 不打扰用户。
    """
    try:
        mixin = get_mixin_key()
        params = wbi_sign({"mid": UID, "ps": "1", "pn": "1"}, mixin)
        url = "https://api.bilibili.com/x/space/arc/search?" + urllib.parse.urlencode(params)
        spi = http_get("https://api.bilibili.com/x/frontend/finger/spi")["data"]
        cookie = f"buvid3={spi['b_3']}; buvid4={spi['b_4']}"
        d = http_get(url, cookie=cookie)
        if d.get("code") != 0:
            return None  # 风控中, 静默跳过
        vlist = d.get("data", {}).get("list", {}).get("vlist", [])
        if not vlist:
            return None
        v = vlist[0]
        return {
            "bvid": v["bvid"],
            "title": v["title"],
            "created": v["created"],
            "url": f"https://www.bilibili.com/video/{v['bvid']}",
        }
    except Exception:
        return None  # 任何网络错误都静默, 等下次cron


def latest_live():
    """查UP主直播间状态。返回 {room_id, live_status, title, url} 或 None。

    直播API (api.live.bilibili.com) 与视频API不同域, 风控宽松, 无需WBI签名。
    live_status: 0=未开播, 1=直播中, 2=轮播中
    """
    try:
        url = f"https://api.live.bilibili.com/room/v1/Room/getRoomInfoOld?mid={UID}"
        d = http_get(url)
        if d.get("code") != 0:
            return None
        data = d.get("data") or {}
        room_id = data.get("roomid")
        if not room_id:
            return None
        return {
            "room_id": room_id,
            "live_status": data.get("liveStatus", 0),
            "title": data.get("title", ""),
            "url": f"https://live.bilibili.com/{room_id}",
        }
    except Exception:
        return None  # 失败静默, 等下次cron


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def main():
    state = load_state()

    # ===== 1. 视频监控 =====
    v = latest_video()
    if v is not None:
        if v["bvid"] != state.get("last_bvid"):
            state["last_bvid"] = v["bvid"]
            state["last_title"] = v["title"]
            state["last_time"] = v["created"]
            if state.get("_video_inited"):
                # 已有基线, 新视频 -> 推送
                ts = time.strftime("%m-%d %H:%M", time.localtime(v["created"]))
                print(f"🔔 {UP_NAME} 发新视频啦!\n📺 {v['title']}\n🕐 发布于 {ts}\n🔗 {v['url']}")
            else:
                # 首次初始化: 只记录基线, 不推送
                state["_video_inited"] = True
                print(f"[初始化] {UP_NAME} 当前最新视频: {v['title']}")
        elif not state.get("_video_inited"):
            # 兼容旧格式state: bvid相同但缺初始化标记 -> 补标记, 不推送
            state["_video_inited"] = True

    # ===== 2. 直播监控 =====
    live = latest_live()
    if live is not None:
        prev_status = state.get("last_live_status", -1)  # -1=从未记录
        cur_status = live["live_status"]
        state["last_live_status"] = cur_status
        # 只有明确的 0->1 转变才推"开播" (避免首跑时已在直播中误报)
        if prev_status == 0 and cur_status == 1:
            print(f"🔴 {UP_NAME} 开播啦!\n🎮 {live['title']}\n🔗 {live['url']}")

    save_state(state)


if __name__ == "__main__":
    main()
