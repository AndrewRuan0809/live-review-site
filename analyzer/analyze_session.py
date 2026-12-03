#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抖音直播复盘系统 · Windows / Mac / Linux 通用一键分析引擎
============================================================
零平台专属依赖、零写死路径，开箱即用：
  1. 跨平台 ffmpeg (imageio-ffmpeg) 自动提取音视频并生成 540p 网页秒开压缩版
  2. 语音转写：支持云端 Whisper 兼容 API 或本地 faster-whisper 离线转写
  3. 屏幕 OCR：使用 rapidocr-onnxruntime (PaddleOCR ONNX) 识别在线人数与公屏下单
  4. 视觉与声学：OpenCV + NumPy 逐秒提取人脸/微笑/动量/声音能量/高亢/语速/6关键帧
  5. 话术与诊断：12 核心锚点 + 空窗/高峰归因 + 宏观状态 + 可选 DeepSeek API 深度增强
  6. 打光 v2.1：多帧 YCbCr 纯肤测光 + 生成 F1 掩码与纯净裁切图，自动合入网站数据
  7. 场景要素与布局（B2 本地规则）：半身桌播实物展示形态门禁 + 抖音 UI 遮挡检测 + 人-货打光平衡 + R1-R6 规则合入
"""

import argparse
from collections import Counter, deque
import datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

try:
    import cv2
except ImportError:
    cv2 = None
try:
    import numpy as np
except ImportError:
    np = None

# ==============================================================================
# 0. 基础路径与配置加载（全相对路径，Windows / Mac / Linux 通用）
# ==============================================================================
ANALYZER_DIR = Path(__file__).resolve().parent
SITE_ROOT = ANALYZER_DIR.parent
INPUT_DIR = ANALYZER_DIR / "input"
WORK_DIR = ANALYZER_DIR / "_work"
OUT_VIDEO_DIR = ANALYZER_DIR / "output_videos"

for _d in (INPUT_DIR, WORK_DIR, OUT_VIDEO_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def load_dotenv():
    env_p = ANALYZER_DIR / ".env"
    if not env_p.exists():
        return
    for raw in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


def get_ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = shutil.which("ffmpeg")
        if exe:
            return exe
        raise RuntimeError("未找到 ffmpeg，请先运行 pip install -r analyzer/requirements.txt")


def fmt_t(sec):
    sec = max(0, int(round(sec or 0)))
    return f"{sec // 60}:{sec % 60:02d}"


def load_js_var(path: Path):
    txt = path.read_text(encoding="utf-8")
    m = re.search(r"=\s*(\{[\s\S]*\})\s*;?\s*$", txt)
    if not m:
        raise ValueError(f"无法解析 JS 文件: {path}")
    return json.loads(m.group(1))


# ==============================================================================
# 1. 话术知识库规则（与全量 34 场 100% 同口径）
# ==============================================================================
FUNC_LIST = [
    ["留人唤需", "#b58a3a"],
    ["深度塑品", "#4c6b8a"],
    ["开价促单", "#b5624a"],
    ["互动答疑", "#8f8570"],
]

BOARD_CFG = [
    ("B1", "一、留人唤需 · 对谁说与痛点", "留人唤需", "#b58a3a", ["A1", "A2", "A3"]),
    ("B2", "二、深度塑品 · 为什么买我", "深度塑品", "#4c6b8a", ["A4", "A5", "A6"]),
    ("B3", "三、开价促单 · 为什么现在买", "开价促单", "#b5624a", ["A7", "A8", "A9"]),
    ("B4", "四、互动答疑 · 信任与兜底", "互动答疑", "#567a38", ["A10", "A11", "A12"]),
]

ANCHOR_PATTERNS = {
    "A1": ("B1", "精准身份锁定（对谁说）", "身份锁定", r"上班|熬夜|中老年|爸妈|父母|宝妈|孕妇|孩子|学生|白领|姐妹|姐姐|阿姨|久坐|30岁|40岁|50岁|25岁|男生|女生|带娃|健身|吃货"),
    "A2": ("B1", "日常体感与痛点画面", "体感痛点", r"疼|酸|胀|累|困|睡不着|失眠|抽筋|掉发|关节|膝盖|便秘|排便|皮肤|暗沉|垮脸|出汗|没劲|难受|长胖|小肚子|油腻|心慌|气短|疲惫|代谢"),
    "A3": ("B1", "具体生活场景绑定", "生活场景", r"早上|晚上|睡前|饭后|饭前|空腹|办公室|出差|火锅|烧烤|奶茶|甜食|外卖|夜宵|运动|换季|餐桌|随身|包里|上班"),
    "A4": ("B2", "同维度量化对比", "同维度对比", r"牛奶|鸡蛋|普通|市面上|别人家|对比|相比|顶|相当于|几倍|纯度|含量|更高|区别|吊打|远远"),
    "A5": ("B2", "核心成分与功效机理链", "功效机理链", r"成分|吸收|维生素|益生菌|活菌|膳食纤维|辅酶|Q10|ATP|供能|能量|胶囊|专利|菌株|配方|复配|毫克|mg|亿|细胞|代谢|软骨|氨糖"),
    "A6": ("B2", "效果周期与用量预期", "效果周期", r"个月|周期|天量|坚持|吃完|连吃|一盒|两盒|三盒|四瓶|季度|半年|一年|28天|30天|90粒"),
    "A7": ("B3", "日常价对比与破价理由", "日常价对比", r"日常|平时|原价|线下|专柜|立减|补贴|破价|大促|专享|到手|今天只要|直接减|省了|优惠"),
    "A8": ("B3", "单日/单次零花钱算账", "单日算账", r"一天|每天|一粒|一颗|一袋|一条|一瓶|划算下来|不到.*块|几块钱|一块|两块|三块|毛钱|奶茶钱"),
    "A9": ("B3", "到手清单与限时收口", "到手清单", r"号链接|1号|2号|拍一发|拍三发|拍3发|送|赠|到手.*瓶|到手.*盒|倒计时|最后|库存|去拍|下单|抢|上车|手速"),
    "A10": ("B4", "反向排除不适宜人群", "反向排除", r"不适合|别拍|不要拍|不用拍|别买|孕妇.*不|小孩.*不|未成年|忌|不需要|别乱花钱"),
    "A11": ("B4", "可核对权威硬证据背书", "硬证据背书", r"检测|报告|认证|专利|蓝帽|临床|销量|第一|进口|澳洲|原产|品牌|官方|背书|未检出|Eurofins|SGS|榜单|复购|好评"),
    "A12": ("B4", "吃法剂量与售后兜底", "吃法与售后", r"一天.*粒|一天.*袋|一天.*次|随餐|温水|饭后|保质期|日期|运费险|售后|退换|正品|怎么吃|服用"),
}

KB_RULES_PATH = SITE_ROOT / "data" / "kb_rules.json"


def load_kb_rules(kb_path: Path = None) -> dict:
    """加载知识库单一事实源（kb_rules.json）：指标定义、60/80分判据、好/差阈值、正反例与同类型标杆。"""
    p = Path(kb_path) if kb_path else KB_RULES_PATH
    if p.exists():
        kb = json.loads(p.read_text(encoding="utf-8"))
        # 同步用 KB 里的最新 pattern 覆盖运行时默认表，确保修改 kb_rules.json 立即生效
        for a in kb.get("talk_anchors", []):
            aid = a["id"]
            if a.get("pattern"):
                ANCHOR_PATTERNS[aid] = (a["board_id"], a["name"], a["short"], a["pattern"])
        return kb
    return {
        "version": "fallback_builtin",
        "benchmarks": [],
        "talk_anchors": [
            dict(id=aid, board_id=v[0], name=v[1], short=v[2], pattern=v[3],
                 thresholds=dict(good_per10=4.0, good_min_hits=4, score_good=8.33, score_mid=6.25, score_miss=0.0))
            for aid, v in ANCHOR_PATTERNS.items()
        ],
        "lighting_rules": {"thresholds": dict(bg_lum_good=170.0, bg_lum_bad=125.0, bg_sat_good=26.0, bg_sat_bad=42.0, face_lum_good=170.0, face_lum_bad=148.0, contrast_good=1.85, contrast_bad=2.08)},
        "emotion_rules": {"thresholds": dict(deep_pitch_min_pct=25.0, idle_max_pct=32.0, addr_per100_good=1.1, addr_per100_warn=0.7, face_rate_good=0.85, face_rate_warn=0.80)},
    }


def score_anchors_from_kb(kb: dict, utts: list, dur_min: float):
    """严格基于 kb_rules.json 的正则、60/80 分阈值与正反例评判 12 项核心话术要点。"""
    kb_map = {a["id"]: a for a in kb.get("talk_anchors", [])}
    anchor_hits = []
    anchor_ev = {a["id"]: [] for a in kb.get("talk_anchors", [])}
    for u in utts:
        tx = u.get("tx", "")
        t0 = u.get("t0", 0)
        matched_ids = []
        for aid, a in kb_map.items():
            pat = a.get("pattern", "")
            if pat and re.search(pat, tx):
                matched_ids.append(aid)
                anchor_hits.append((t0, aid))
                if len(anchor_ev[aid]) < 3:
                    anchor_ev[aid].append(dict(t=round(float(t0), 1), tx=tx[:60]))
        u["anchors"] = matched_ids

    boards, total_score = [], 0.0
    for bid, btitle, bshort, bcol, aids in BOARD_CFG:
        items, b_sc, g_cnt, m_cnt = [], 0.0, 0, 0
        for aid in aids:
            a = kb_map[aid]
            th = a.get("thresholds", {})
            good_per10 = float(th.get("good_per10", 4.0))
            good_min = int(th.get("good_min_hits", 4))
            sc_good = float(th.get("score_good", 8.33))
            sc_mid = float(th.get("score_mid", 6.25))
            sc_miss = float(th.get("score_miss", 0.0))

            n_hit = sum(1 for _, h_aid in anchor_hits if h_aid == aid)
            per10 = round(n_hit / max(0.5, dur_min) * 10.0, 2)
            if n_hit == 0:
                tier, sc = "无", sc_miss
                m_cnt += 1
            elif per10 >= good_per10 and n_hit >= good_min:
                tier, sc = "良好", sc_good
                g_cnt += 1
            else:
                tier, sc = "及格", sc_mid
            b_sc += sc
            items.append(dict(
                id=aid, name=a["name"], short=a["short"], tier=tier, n=n_hit, per10=per10,
                kb_ref=a.get("kb_ref", ""), emp_tag=a.get("emp_tag", ""),
                std_mid=a.get("std_mid", ""), std_good=a.get("std_good", ""),
                ev=anchor_ev[aid], speak_tip=a.get("speak_tip", ""), visual_tip=a.get("visual_tip", ""),
            ))
        b_sc = round(min(25.0, b_sc), 1)
        total_score += b_sc
        boards.append(dict(id=bid, title=btitle, short=bshort, color=bcol, score=b_sc, max=25, pct=int(round(b_sc / 25 * 100)), good_cnt=g_cnt, miss_cnt=m_cnt, items=items))
    return boards, round(total_score, 1)


def eval_benchmark_diff_from_kb(kb: dict, meta: dict, boards: list, lt_item: dict = None) -> dict:
    """基于 kb_rules.json 中的同类型标杆，直接给出和同类型标杆差在哪 3 个动作。"""
    bms = kb.get("benchmarks", [])
    tl = str(meta.get("tier_label") or "")
    on = meta.get("median_online")
    key = "T1"
    if "T4" in tl or (on is not None and on >= 1000):
        key = "T4"
    elif "T3" in tl or (on is not None and on >= 300):
        key = "T3"
    elif "T2" in tl or (on is not None and on >= 100):
        key = "T2"
    bm = next((b for b in bms if b["key"] == key), bms[-1] if bms else None)
    if not bm:
        return {}

    B = bm["metrics"]
    pm = (lt_item or {}).get("pixel_metrics") or {}
    miss_items = [it for b in boards for it in b.get("items", []) if it.get("tier") in ("无", "漏讲")]
    diffs = []

    if pm:
        if pm.get("bg_sat", 0) > B["bg_sat"] + 15:
            diffs.append(dict(prio=95 + min(20, pm["bg_sat"] - B["bg_sat"]), dim="场景背景", title="降低背景色彩饱和度（撤掉大红墙与杂乱贴片）", cmp=f"本场 {pm['bg_sat']} vs 标杆 {B['bg_sat']}", act=f"同体量标杆背景饱和度为 {B['bg_sat']}，建议更换为浅白或浅米色净墙并精简贴片。"))
        if pm.get("bg_lum", 200) < B["bg_lum"] - 30:
            diffs.append(dict(prio=90 + min(20, (B["bg_lum"] - pm["bg_lum"]) / 3), dim="背景亮度", title="提高背景环境补光", cmp=f"本场 {pm['bg_lum']} vs 标杆 {B['bg_lum']}", act=f"背景比标杆暗 {round(B['bg_lum'] - pm['bg_lum'])} 档，建议开足背景泛光灯拉亮墙面。"))
        if pm.get("face_lum", 200) < B["face_lum"] - 18:
            diffs.append(dict(prio=88 + min(18, (B["face_lum"] - pm["face_lum"]) / 2), dim="主播面光", title="前移柔光主灯提亮面部肤色", cmp=f"本场 {pm['face_lum']} vs 标杆 {B['face_lum']}", act="将柔光主灯调至正前上方 30–45° 补亮面部。"))

    if len(miss_items) >= 2:
        diffs.append(dict(prio=84 + len(miss_items) * 3, dim="话术复盘", title=f"开播前补齐 {len(miss_items)} 项未讲要点", cmp=f"未讲 {len(miss_items)}/12 项", act="优先补进手卡：" + "、".join(it["short"] for it in miss_items[:3])))

    deep = meta.get("deep_pitch_pct")
    if deep is not None and deep < min(35.0, B["deep_pitch"] - 10):
        diffs.append(dict(prio=82 + min(15, B["deep_pitch"] - deep), dim="讲品深度", title="提高深度讲品占比、压缩无效过渡", cmp=f"本场 {deep:.0f}% vs 标杆 {B['deep_pitch']:.0f}%", act="答疑后立刻带回产品卖点与链接收口。"))

    addr = meta.get("addr_per100")
    if addr is not None and addr < max(0.7, B["addr"] * 0.6):
        diffs.append(dict(prio=76 + min(12, (B["addr"] - addr) * 6), dim="人群称呼", title="提高目标人群定向称呼频率", cmp=f"本场 {addr:.2f} vs 标杆 {B['addr']}/百字", act="每轮开场与进人节点高频喊出目标人群专属称呼。"))

    fr = meta.get("face_rate")
    if fr is not None and fr * 100 < B["face_rate"] - 8:
        diffs.append(dict(prio=75 + min(12, B["face_rate"] - fr * 100), dim="主播出镜", title="保证主播出镜连贯性（避免长时间切走人脸）", cmp=f"本场 {fr*100:.0f}% vs 标杆 {B['face_rate']:.0f}%", act="切详情页或手部示范时改用画中画，避免超过 15 秒无主脸。"))

    diffs.sort(key=lambda x: x["prio"], reverse=True)
    top3 = diffs[:3]
    while len(top3) < 3:
        if len(top3) == 0:
            top3.append(dict(prio=50, dim="整体表现", title="核心维度已接近同体量标杆水平", cmp=f"对标 {bm['sid']} {bm['name']}", act="保持现有节奏并重点放大成交高峰段的促单收口动作。"))
        elif len(top3) == 1:
            top3.append(dict(prio=45, dim="节奏复用", title="固化高峰段卖点与促单顺序", cmp=f"单/分 {meta.get('orders_pm') or '—'} vs 标杆 {B['opm']}", act="将本场成交高峰段的话术顺序复制到每轮前 2 分钟。"))
        else:
            top3.append(dict(prio=40, dim="表达起伏", title="拉开讲品与促单的语速音量落差", cmp="同体量标杆节奏标准", act="讲品时语速放慢重读数字，报价前留出半秒停顿再拉高音量促单。"))

    return dict(
        kb_version=kb.get("version", ""),
        tier_key=bm["key"],
        tier_label=bm["label"],
        benchmark_sid=bm["sid"],
        benchmark_name=bm["name"],
        is_self=(meta.get("id") == bm["sid"]),
        top3_actions=top3,
    )


EMOJI_CLEAN_RE = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u23E9-\u23FA\u25AA-\u25FE\u2B50-\u2B55\uFE0F]")

BEST_DESIGN_BY_TIER = {
    "T4": dict(sid="31", name="刘媛媛·1121钙尔奇", tier="T4 超大场", img="keyframes/32/01_smile.jpg", clean_img="lighting_verify/31_clean.jpg"),
    "T3": dict(sid="28", name="OXYENERGY 氧气能量·1121", tier="T3 品牌大场", img="keyframes/29/01_smile.jpg", clean_img="lighting_verify/28_clean.jpg"),
    "T2": dict(sid="23", name="诺特兰德·1114主播2", tier="T2 成长中场", img="keyframes/24/01_smile.jpg", clean_img="lighting_verify/23_clean.jpg"),
    "T1": dict(sid="27", name="CPTKING 赛霸·1115", tier="T1 起步小场", img="keyframes/28/01_smile.jpg", clean_img="lighting_verify/27_clean.jpg"),
}


def clean_display_text(s: str) -> str:
    """统一清洗展示文本：清除 Emoji、P0/P1/P2 标签、锚点及夸张口语词。"""
    if not isinstance(s, str):
        return s
    s = EMOJI_CLEAN_RE.sub("", s)
    repls = [
        ("（建议按 P0→P1→P2 顺序逐层收口）", ""),
        ("建议按下方 P0→P1→P2 顺序逐层收口", "建议按以下具体模块逐项改进"),
        ("P0 场景打光立改", "场景灯光调整"),
        ("P1 话术漏项补齐", "话术要点补充"),
        ("P1 促单与空窗承接", "断单时段调整"),
        ("P2 情绪与手卡训练", "表达与手卡配合"),
        ("核心 P0（全行业最高频硬伤）", "核心必改项（全行业最高频问题）"),
        ("核心 P0", "核心必改项"),
        ("核心 P1", "重点优化项"),
        ("重要 P1", "重点优化项"),
        ("P0：", ""),
        ("P1：", ""),
        ("P2：", ""),
        ("话术锚点", "话术要点"),
        ("12 锚点", "话术复盘"),
        ("12锚点", "话术复盘"),
        ("12 项核心锚点", "12 项话术要点"),
        ("12项核心锚点", "12项话术要点"),
        ("漏讲锚点", "未讲要点"),
        ("价格锚点", "日常价对比"),
        ("价值/价格锚点", "价格对比"),
        ("画面锚点", "画面重点"),
        ("视觉锚点", "视觉重点"),
        ("锚点", "要点"),
        ("翻车", "不达标"),
        ("抄作业", "标杆参考"),
        ("死区", "遮挡区"),
        ("盖死", "严重遮挡"),
        ("白扔", "流失"),
        ("吊打", "明显优于"),
        (" · 参考", ""),
        ("（参考）", ""),
        ("参考·待校准", ""),
        ("，慎给绝对分", ""),
    ]
    for old, new in repls:
        s = s.replace(old, new)
    return re.sub(r"\s{2,}", " ", s).strip()


def resolve_best_design_ref(meta: dict) -> dict:
    """按体量层级返回同类型最优直播间实景设计参考（替代模拟打光图）。"""
    tl = str((meta or {}).get("tier_label") or "")
    on = (meta or {}).get("median_online")
    key = "T1"
    if "T4" in tl or (on is not None and on >= 1000):
        key = "T4"
    elif "T3" in tl or (on is not None and on >= 300):
        key = "T3"
    elif "T2" in tl or (on is not None and on >= 100):
        key = "T2"
    return dict(BEST_DESIGN_BY_TIER.get(key, BEST_DESIGN_BY_TIER["T3"]))


def build_reliable_check_items(meta: dict) -> list:
    """仅输出 100% 客观可准确判定的 4 项表现核验，并用清晰通俗的业务语言逐项写明问题与改法。"""
    m = meta or {}
    items = []

    # 1. 语速与快慢节奏
    cps = m.get("cps_live")
    pace = m.get("pace_ratio")
    pause = m.get("pause_ratio")
    if cps is not None:
        cps_ok = 5.0 <= cps <= 6.4
        pace_ok = (pace is None) or (pace >= 0.96)
        ok = cps_ok and pace_ok
        pause_txt = f"，停顿留白占比 {round(pause * 100)}%" if pause is not None else ""
        if ok:
            desc = (
                f"整场口播语速稳定在 {cps:.1f} 字/秒（舒适区间为 5.0–6.4 字/秒）{pause_txt}。"
                + (f"讲解痛点与成分时语速偏稳、切到报价促单时明显提速（快慢比 {pace:.2f}），听感张弛有度，观众容易跟上节奏。"
                   if pace is not None else "语速整体清晰易懂，节奏稳定。")
            )
        else:
            reasons = []
            if cps > 6.4:
                reasons.append(f"语速偏快（{cps:.1f} 字/秒，高于 6.4 字/秒），重点数字与成分容易一扫而过")
            elif cps < 5.0:
                reasons.append(f"语速偏慢（{cps:.1f} 字/秒，低于 5.0 字/秒），信息密度偏低，新进观众易划走")
            if pace is not None and pace < 0.96:
                reasons.append(f"讲产品卖点时反而比催下单还快（快慢比 {pace:.2f}），缺乏重点停顿")
            desc = (
                f"当前问题：{'；'.join(reasons)}{pause_txt}。"
                "改进方法：讲解核心成分、日常价对比和适用人群时主动放慢语速，把关键数字重读并停顿半秒，再切到报价催单时提速。"
            )
        items.append(dict(name="语速与快慢节奏", status="达标" if ok else "待优化", detail=desc))

    # 2. 人群称呼与互动感
    addr = m.get("addr_per100")
    dlg = m.get("dialogue_ratio")
    if addr is not None or dlg is not None:
        addr_ok = (addr is None) or (addr >= 1.1)
        dlg_ok = (dlg is None) or (dlg >= 0.35)
        ok = addr_ok and dlg_ok
        addr_str = f"平均每百字喊出 {addr:.2f} 次目标人群称呼（达标线 ≥1.1 次）" if addr is not None else ""
        dlg_str = f"以“你/咱们”为主的对话视角占比 {round(dlg * 100)}%（达标线 ≥35%）" if dlg is not None else ""
        mid_sep = "，" if (addr_str and dlg_str) else ""
        if ok:
            desc = f"{addr_str}{mid_sep}{dlg_str}。主播能持续把屏幕外的新进观众拉进对话中，互动代入感强，有助于留住自然流量。"
        else:
            desc = (
                f"当前表现：{addr_str}{mid_sep}{dlg_str}，偏向单向背稿介绍。"
                "改进方法：每讲完 2 句话或看到进人提示时，立刻喊出具体目标人群称呼（如“熬夜上班的姐妹”“家里给父母买的”），多用“你平时是不是也这样”替代“我们公司/我们产品”。"
            )
        items.append(dict(name="人群称呼与互动感", status="达标" if ok else "待优化", detail=desc))

    # 3. 表达流畅度（口头重复词）
    part = m.get("particle_per100")
    if part is not None:
        ok = part <= 1.5
        if ok:
            desc = (
                f"每百字仅出现 {part:.2f} 次“对吧/是不是/好不好/哈”等口头填充词（达标线 ≤1.5 次），"
                "口播干脆连贯、断句清晰，能树立可靠专业的主播形象。"
            )
        else:
            desc = (
                f"每百字出现 {part:.2f} 次“对吧/是不是/好不好/哈”等口头填充词（高于 1.5 次），"
                "高频反复确认会削弱主播权威感并打断观众听感。改进方法：将口头“是不是”改为直接陈述结论或直接给出购买理由，句子之间用简短停顿替代语气词。"
            )
        items.append(dict(name="表达流畅度（口头重复词）", status="达标" if ok else "待优化", detail=desc))

    # 4. 主播出镜连贯性
    fr = m.get("face_rate")
    nof = m.get("max_noface_s")
    if fr is not None:
        nof_ok = (nof is None) or (nof < 18)
        ok = (fr >= 0.85) and nof_ok
        nof_txt = f"，单次连续离开镜头最长 {int(round(nof))} 秒" if nof is not None else ""
        if ok:
            desc = (
                f"全片主播正脸出镜占比达 {round(fr * 100)}%（达标线 ≥85%）{nof_txt}，"
                "新观众随时划进直播间都能第一时间看到主播真人讲解，信任感稳固。"
            )
        else:
            desc = (
                f"全片主播正脸出镜占比 {round(fr * 100)}%（达标线 ≥85%）{nof_txt}。"
                "长时间切走主播镜头会让新进流量误以为是录播或空场而直接划走。改进方法：展示商品详情页或近景特写时尽量保留主播半身或画中画，单次切屏不要超过 15 秒。"
            )
        items.append(dict(name="主播出镜连贯性", status="达标" if ok else "待优化", detail=desc))

    return items


def enrich_gap_analysis(ga: dict, mean_vh: float = None, mean_cps: float = None) -> dict:
    """将断单时段归因统一整理为清晰分点结构，并清理夸张口语表述。"""
    if not isinstance(ga, dict):
        return ga
    gaps = ga.get("gaps") or []
    for g in gaps:
        cat = clean_display_text(g.get("category") or "成交断档")
        g["category"] = cat
        inflow = g.get("inflow")
        dur = g.get("dur_mins", 1)
        func = clean_display_text(g.get("func") or "当前环节")
        vh = g.get("vh")
        fr = g.get("face_rate")
        sm = g.get("smile_avg")
        addr_pm = g.get("addr_pm")

        # 现象点
        if cat == "有流量没接住" or (inflow is not None and inflow >= 5):
            pt1 = f"流量与成交：{g.get('span','')} 持续 {dur} 分钟，进场 {inflow if inflow is not None else '较高'} 人/分但成交 0 单，属于有流量未接住。"
            cause_clean = f"该时段进场 {inflow if inflow is not None else '正常'} 人/分但成交 0 单，说明正在讲的内容或报价未能打消新进观众犹豫。"
            fix_clean = "先用 1 句话点明适用人群和日常困扰，再报出日常价对比、单日花费和明确链接号收口。"
        elif "断档" in cat:
            pt1 = f"流量与成交：{g.get('span','')} 持续 {dur} 分钟，进场人数回落（{inflow if inflow is not None else 0} 人/分）且成交 0 单。"
            cause_clean = "该时段直播间自然进人明显偏少，同时缺少拉停留的话术钩子。"
            fix_clean = "立刻用具体人群称呼加日常痛点画面留住现有观众，再快速切回主力商品卖点。"
        else:
            pt1 = f"流量与成交：{g.get('span','')} 持续 {dur} 分钟成交 0 单，当前处于「{func}」环节。"
            cause_clean = "该时段缺少明确的报价对比或下单引导，节奏偏平淡。"
            fix_clean = "每讲解 90 秒必须做一次明确的到手清单与链接指引，并把语速音量提起来。"

        # 话术与状态表现点
        state_bits = [f"主讲「{func}」"]
        if fr is not None:
            state_bits.append(f"出镜 {round(fr * 100)}%")
        if sm is not None:
            state_bits.append(f"微笑 {sm:.2f}")
        if addr_pm is not None:
            state_bits.append(f"称呼 {addr_pm:.1f} 次/分")
        if vh is not None:
            vh_note = f"声音能量 {vh:.1f}" + ("（偏平）" if (mean_vh and vh < mean_vh - 1.5) else "")
            state_bits.append(vh_note)
        pt2 = "同期状态：" + "，".join(state_bits) + "。"

        old_cause = clean_display_text(g.get("cause") or "")
        old_fix = clean_display_text(g.get("fix") or "")
        if old_cause and ("疑似" not in old_cause and "锚点" not in old_cause and len(old_cause) <= 48):
            cause_clean = old_cause
        if old_fix and ("甩" not in old_fix and "破冰" not in old_fix and "锚点" not in old_fix and len(old_fix) <= 55):
            fix_clean = old_fix

        g["cause"] = cause_clean
        g["fix"] = fix_clean
        g["detail_points"] = [
            pt1,
            pt2,
            f"调整动作：{fix_clean}"
        ]
    return ga


def build_structured_macro_analysis(meta: dict, r_scores: list, ga: dict, peaks: list, boards: list, existing_ma: dict = None) -> dict:
    """生成分点清晰、无截断省略号、无内部黑话的整场走势与人群匹配结构。"""
    m = meta or {}
    ma = dict(existing_ma or {})
    trend_tag = clean_display_text(ma.get("trend_tag") or m.get("trend_tag") or "全程状态平稳")
    crowd_fit_tag = clean_display_text(ma.get("crowd_fit_tag") or m.get("crowd_fit_tag") or "基本匹配")
    ma["trend_tag"] = trend_tag
    ma["crowd_fit_tag"] = crowd_fit_tag

    # 1. 状态走势分点
    trend_points = []
    if r_scores and len(r_scores) >= 3:
        s1, s2, s3 = r_scores[0], r_scores[1], r_scores[2]
        trend_points.append(f"三段状态变化：前段 {s1.get('score','—')} 分 → 中段 {s2.get('score','—')} 分 → 后段 {s3.get('score','—')} 分，整体表现为「{trend_tag}」。")
        trend_points.append(f"出镜与表情：后段出镜率 {s3.get('face_pct','—')}%（开场 {s1.get('face_pct','—')}%），微笑值由 {s1.get('smile',0):.2f} 变化至 {s3.get('smile',0):.2f}。")
    else:
        fr_p = round((m.get("face_rate") or 0) * 100)
        trend_points.append(f"整场状态判断为「{trend_tag}」，主播出镜率 {fr_p}%，平均微笑度 {m.get('smile_mean') or 0:.2f}。")

    # 2. 成交与断单对比分点
    biz_points = []
    if peaks:
        pk = peaks[0]
        biz_points.append(f"成交高峰：出现在 {pk.get('span','')}，单分钟成交 {pk.get('orders','—')} 单（主讲「{clean_display_text(pk.get('func',''))}」）。")
    gap_mins = (ga or {}).get("gap_mins")
    gap_rate = (ga or {}).get("gap_rate_pct")
    if gap_mins == 0:
        biz_points.append("断单控制：全程未出现 0 单空窗，流量承接与收口连贯。")
    elif gap_mins is not None:
        hi_cnt = len([g for g in ((ga or {}).get("gaps") or []) if g.get("category") == "有流量没接住"])
        biz_points.append(f"断单情况：共 {gap_mins} 分钟成交 0 单（空窗率 {gap_rate}%），其中 {hi_cnt} 段属于进人后未及时收口导致流失。")

    # 3. 人群与主播匹配度分点（完整补齐，绝不出现省略号截断）
    bp = ma.get("brand_persona") or {}
    crowd_points = []
    arch = clean_display_text(bp.get("archetype") or m.get("crowd") or "目标消费人群")
    psych = clean_display_text(bp.get("psychology") or "看重产品成分安全、实际效果与明确性价比，需要通过生活场景和事实依据建立购买信任。")
    exp_style = clean_display_text(bp.get("expected_style") or "顾问式清晰讲解风格：形象干净整洁、重点卖点放慢讲透、报价清晰直接。")
    look = clean_display_text(m.get("look") or "常规主播形象")
    scene = clean_display_text(m.get("scene") or "常规直播间环境")
    fit_note = clean_display_text(m.get("fit_note") or "")

    crowd_points.append(f"目标客群（{arch}）：{psych}")
    crowd_points.append(f"适配主播风格：{exp_style}")
    crowd_points.append(f"本场实际表现：主播状态为「{look}」，直播环境为「{scene}」，综合判定为「{crowd_fit_tag}」{('（' + fit_note + '）') if fit_note else ''}。")

    miss_names = [it.get("short") for b in (boards or []) for it in b.get("items", []) if it.get("tier") in ("无", "漏讲")]
    fix_hints = []
    if (m.get("addr_per100") or 1.1) < 1.0:
        fix_hints.append("提高目标人群专属称呼频率")
    if miss_names:
        fix_hints.append(f"补齐未讲到的「{'、'.join(miss_names[:2])}」")
    if (m.get("smile_mean") or 0) < 0.08:
        fix_hints.append("开场与报价时增加自然微笑互动")
    if not fix_hints:
        fix_hints.append("保持当前主播形象与节奏，持续优化画面洁净度与报价收口")
    crowd_points.append("针对性调整方向：" + "，".join(fix_hints) + "。")

    ma["headline"] = clean_display_text(ma.get("headline") or f"整场呈现{trend_tag}，人员配置{crowd_fit_tag}")
    ma["sections"] = [
        dict(title="整场状态走势", points=trend_points),
        dict(title="成交高峰与断单对比", points=biz_points if biz_points else ["暂无分钟级弹幕成交统计。"]),
        dict(title="目标人群与主播匹配度", points=crowd_points),
    ]
    # 同步刷新兼容 bullets（全分点干净语言，不再保留截断长段）
    ma["bullets"] = [
        dict(label="状态走势", text=" ".join(trend_points)),
        dict(label="成交与断单", text=" ".join(biz_points) if biz_points else "暂无分钟级成交明细。"),
        dict(label="人群匹配", text=crowd_points[0]),
        dict(label="调整方向", text=crowd_points[-1]),
    ]
    if bp:
        bp["archetype"] = arch
        bp["psychology"] = psych
        bp["expected_style"] = exp_style
        if bp.get("ideal_look"):
            bp["ideal_look"] = clean_display_text(bp["ideal_look"])
        ma["brand_persona"] = bp
    return ma


def build_direct_optimizations(meta: dict, boards: list, ga: dict, peaks: list, lt_item: dict = None, se_item: dict = None, kb: dict = None) -> list:
    """取消 P0/P1/P2 标签，直接按业务模块输出「哪里有问题 → 具体怎么优化」，禁止拼接错字转写。"""
    m = meta or {}
    kb = kb or load_kb_rules()
    kb_map = {a["id"]: a for a in kb.get("talk_anchors", [])}
    pm = (lt_item or {}).get("pixel_metrics") or {}
    groups = []

    # 1. 场景与灯光优化
    light_items = []
    if pm:
        if pm.get("bg_sat", 0) >= 35:
            light_items.append(dict(
                problem=f"背景颜色过艳偏重（饱和度 {pm['bg_sat']}，建议 ≤26），容易造成视觉疲劳并显得杂乱。",
                action="撤掉大红背景或高饱和花哨边框，换成浅米白或浅灰白净墙，开播当天即可完成。"
            ))
        if pm.get("bg_lum", 200) < 165:
            light_items.append(dict(
                problem=f"背景环境偏暗（亮度 {pm['bg_lum']}，建议 ≥170），整体缺乏通透高级感。",
                action="在背景墙斜上方增加一盏泛光补光灯，把背景亮度抬到 170 以上，让人物与背景清晰分离。"
            ))
        if pm.get("face_lum", 200) < 165:
            light_items.append(dict(
                problem=f"主播面部受光偏暗（纯肤亮度 {pm['face_lum']}，建议 ≥170），影响第一眼亲和度。",
                action="将带柔光罩的主灯调至摄像头正前上方 30–45° 补亮人脸，同时注意不要让桌面白色包装反光过曝。"
            ))
        if pm.get("contrast", 1.5) > 1.95:
            light_items.append(dict(
                problem=f"面部明暗反差偏硬（光比 {pm['contrast']}，建议 ≤1.85），存在局部暗影。",
                action="给主灯加上双层柔光罩或正前方加一块反光板，柔和脸部阴影过渡。"
            ))
    if not light_items:
        light_items.append(dict(
            problem="当前直播间整体亮度与背景色彩协调度已达标。",
            action="保持现有灯位与浅色干净背景，开播前确认产品包装正面无强反光即可。"
        ))
    groups.append(dict(key="light", title="场景与灯光优化", tab="scene", items=light_items))

    # 2. 画面布局与贴片元素优化
    layout_items = []
    if se_item and se_item.get("adapted"):
        for act in (se_item.get("top3_actions") or [])[:3]:
            act_c = clean_display_text(act)
            if "达标" in act_c and len(se_item.get("top3_actions") or []) <= 1:
                continue
            if "顶部" in act_c:
                prob = "顶部黄金区未放直接利益点或硬参数。"
            elif "遮挡" in act_c or "72%" in act_c or "上移" in act_c or "底部" in act_c:
                prob = "画面底部关键卖点或资质文字落入公屏/弹窗遮挡区。"
            elif "手卡" in act_c or "参照物" in act_c:
                prob = "缺少大字对比手卡或桌面实物参照，静音用户难以快速看懂卖点。"
            elif "背景" in act_c or "贴片" in act_c:
                prob = "画面背景颜色过重或贴片过多，整体视觉不够聚焦。"
            else:
                prob = "桌面与画面细节可进一步规整。"
            layout_items.append(dict(problem=prob, action=act_c))
        sem = se_item.get("metrics") or {}
        if (sem.get("max_ui_overlap_pct") or 0) >= 30 and not any("遮挡" in x["action"] or "72%" in x["action"] for x in layout_items):
            layout_items.insert(0, dict(
                problem=f"屏幕下方重要卖点或资质文字被公屏与商品弹窗遮挡约 {sem['max_ui_overlap_pct']}%。",
                action="把下半屏（画面底部 28% 区域）内的销量榜单、成分换算等文字上移到顶部副条、左侧空白区，或直接做成主播手举大牌子。"
            ))
    if not layout_items:
        layout_items.append(dict(
            problem="画面主体与贴片避让规范良好（非桌播特殊形态已按边界跳过硬性排版要求）。" if (se_item and not se_item.get("adapted")) else "画面贴片与产品摆放整体清晰规范。",
            action="保持顶部写清核心卖点与价格、左侧常驻适用人群与吃法卡，桌面不放无关私物。"
        ))
    groups.append(dict(key="layout", title="画面布局与贴片优化", tab="scene_el", items=layout_items[:3]))

    # 3. 话术内容与断单时段优化（彻底告别难懂的错字转写碎片）
    talk_items = []
    gaps = (ga or {}).get("gaps") or []
    hi_gaps = [g for g in gaps if g.get("category") == "有流量没接住"]
    focus_gaps = (hi_gaps + [g for g in gaps if g not in hi_gaps])[:2]
    best_peak = peaks[0] if peaks else None

    for g in focus_gaps:
        span = g.get("span", "")
        inflow = g.get("inflow")
        func = clean_display_text(g.get("func") or "当前环节")
        inflow_txt = f"期间每分钟进场约 {inflow} 人" if inflow is not None else "期间有自然流量进入"
        prob = f"断单时段 {span}（{g.get('category','0单空窗')}）：主播正在讲「{func}」，{inflow_txt}，但整分钟成交为 0 单。"
        act = g.get("fix") or "先说清适用人群和日常困扰，再给出日常价对比、单日花费和明确链接号收口。"
        if best_peak and best_peak.get("span"):
            act += f"（可对比回看本场高峰时段 {best_peak['span']} 成交 {best_peak.get('orders','')} 单的衔接方式）"
        talk_items.append(dict(
            problem=prob,
            action=act,
            jump_sec=g.get("t0"),
            jump_label=f"回看 {span} 原视频",
            peak_sec=best_peak.get("t0") if best_peak else None,
            peak_label=f"对比高峰 {best_peak['span']}" if best_peak else "",
        ))

    flat_items = [it for b in (boards or []) for it in b.get("items", [])]
    miss_items = [it for it in flat_items if it.get("tier") in ("无", "漏讲")]
    mid_items = [it for it in flat_items if it.get("tier") == "及格"]
    prio_order = ["A2", "A4", "A5", "A7", "A1", "A8", "A11", "A9", "A3", "A6", "A12", "A10"]
    prio_idx = lambda aid: prio_order.index(aid) if aid in prio_order else 99
    weak_list = sorted(miss_items, key=lambda x: prio_idx(x["id"]))[:2] or sorted(mid_items, key=lambda x: prio_idx(x["id"]))[:1]

    for w in weak_list:
        kba = kb_map.get(w["id"], {})
        is_miss = w.get("tier") in ("无", "漏讲")
        sname = clean_display_text(w.get("short") or w.get("name") or "")
        speak_tip = clean_display_text(w.get("speak_tip") or kba.get("speak_tip") or "")
        visual_tip = clean_display_text(w.get("visual_tip") or kba.get("visual_tip") or "")
        pos_ex = (kba.get("positive_examples") or [None])[0]
        if is_miss:
            prob = f"话术缺少「{sname}」：整场几乎没有讲到这一关键下单理由，观众容易因为没听明白而犹豫离开。"
        else:
            prob = f"话术「{sname}」讲得偏浅（提及 {w.get('n',1)} 次）：只是一带而过，缺少让观众立刻有体感的对比数字或画面。"
        act_parts = []
        if speak_tip:
            act_parts.append(f"口播改法：{speak_tip}。")
        if visual_tip:
            act_parts.append(f"手卡配合：{visual_tip}。")
        talk_items.append(dict(
            problem=prob,
            action=" ".join(act_parts) if act_parts else "结合产品卖点补充具体数字对比和适用场景。",
            bench_sid=pos_ex.get("sid") if pos_ex else None,
            bench_label=f"查看标杆示范（{pos_ex.get('sid')} {pos_ex.get('name')}）" if pos_ex else "",
        ))

    if not talk_items:
        talk_items.append(dict(
            problem="本场成交连贯无断档，12 项核心话术要点均已覆盖。",
            action="保持当前讲品与报价节奏，继续固化高成交时段的表达顺序。"
        ))
    groups.append(dict(key="talk", title="话术内容与断单时段优化", tab="talk", items=talk_items))

    # 4. 主播表达与状态优化
    emo_items = []
    for chk in build_reliable_check_items(m):
        if chk["status"] != "达标":
            emo_items.append(dict(problem=f"{chk['name']}需要改进", action=chk["detail"]))
    if not emo_items:
        emo_items.append(dict(
            problem="语速节奏、人群称呼、表达流畅度与出镜连贯性均已达标。",
            action="保持当前状态，报价和倒计时瞬间适当放大音量与表情感染力。"
        ))
    groups.append(dict(key="emo", title="主播表达与状态优化", tab="emo", items=emo_items))

    return groups


ADDR_WORDS = ["姐姐们", "姐姐", "家人们", "家人", "宝宝们", "宝宝", "宝贝", "大家", "姐妹们", "姐妹", "各位", "老粉", "宝妈", "妈妈们", "叔叔", "阿姨", "朋友们"]
PARTICLE_WORDS = ["对不对", "是不是", "好不好", "好吧", "好吗", "对吧", "看到没", "是吧", "哈", "呀", "呢", "啊"]
URGE_WORDS = ["321", "三二一", "抢光", "倒计时", "去拍", "下单", "手速", "抢", "加单", "最后", "名额", "上车", "拍下", "抓紧", "赶紧"]

ROUND_CLOSE_RE = re.compile(r"321|三二一|上链接|去拍|下单|手速|倒计时|抢光|拍一发|拍三发|拍3发|到手|号链接|最后.*单|库存|上车|抓紧|赶紧拍|拼手速|链接给")
ROUND_RESTART_RE = re.compile(r"刚进来|新进来|新进|欢迎.*进入|再给大家|再来一遍|重新讲|下一波|过一遍|先别走|没拍到.*听|给新来的|听好了|重新说")


def segment_business_rounds(D: dict) -> list:
    """高置信度（宁缺毋滥）真实业务循环轮次切分：仅在检测到清晰「促单收口 → 新一轮留人/塑品」且完整闭环率≥60%时输出，否则返回空列表不硬切。"""
    meta = D.get("meta") or {}
    utts = D.get("utts") or []
    series = D.get("series") or []
    mstats = D.get("minute_stats") or []
    dur_s = int(round(meta.get("dur_s") or (len(series) if series else 600)))
    if not utts or dur_s < 240:
        meta["biz_rounds_reliable"] = False
        meta["biz_rounds_note"] = "时长不足或无转写，不切分轮次"
        return []

    def open_snippet(start_idx: int) -> str:
        buf = ""
        for k in range(start_idx, min(len(utts), start_idx + 4)):
            t = str(utts[k].get("tx", "")).strip()
            if not t:
                continue
            buf = (buf + " " + t).strip() if buf else t
            if len(buf) >= 24:
                break
        return buf[:36]

    u_info = []
    for i, u in enumerate(utts):
        tx = str(u.get("tx", ""))
        fn = str(u.get("fn", ""))
        t0 = float(u.get("t0", 0))
        t1 = float(u.get("t1", t0 + 2))
        is_close = (fn == "开价促单") or bool(ROUND_CLOSE_RE.search(tx))
        is_pitch = fn in ("留人唤需", "深度塑品")
        is_restart = bool(ROUND_RESTART_RE.search(tx))
        u_info.append((i, t0, t1, fn, is_close, is_pitch, is_restart, tx))

    # 1) 仅保留明确促单收口块（持续 >= 10s 或 >= 2 句强促单）
    close_blocks = []
    cur = None
    for idx, t0, t1, fn, is_close, is_pitch, is_restart, tx in u_info:
        if is_close:
            if cur is None:
                cur = [t0, t1, 1, idx, idx]
            elif t0 - cur[1] <= 22.0:
                cur[1] = max(cur[1], t1)
                cur[2] += 1
                cur[4] = idx
            else:
                if (cur[1] - cur[0] >= 10.0) or cur[2] >= 2:
                    close_blocks.append(cur)
                cur = [t0, t1, 1, idx, idx]
    if cur and ((cur[1] - cur[0] >= 10.0) or cur[2] >= 2):
        close_blocks.append(cur)

    # 2) 严格高置信切点：绝不做超长段强行均分兜底！
    MIN_ROUND_S, MIN_TAIL_S = 120.0, 90.0
    cuts = [(0.0, "首轮开场", open_snippet(0))]
    for cb_t0, cb_t1, cb_cnt, cb_i0, cb_i1 in close_blocks:
        last_cut = cuts[-1][0]
        if cb_t1 - last_cut < MIN_ROUND_S or dur_s - cb_t1 < MIN_TAIL_S:
            continue
        best = None
        for j in range(cb_i1 + 1, len(u_info)):
            _, jt0, jt1, jfn, jc, jp, jr, jtx = u_info[j]
            if jt0 - cb_t1 > 65.0:
                break
            if jt0 - last_cut < MIN_ROUND_S or dur_s - jt0 < MIN_TAIL_S:
                continue
            if jr:
                best = (jt0, "促单收口→新客重启", open_snippet(j))
                break
            if jp and not jc:
                pitch_dur = 0.0
                for k in range(j, len(u_info)):
                    if u_info[k][1] - jt0 > 28.0:
                        break
                    if u_info[k][5] and not u_info[k][4]:
                        pitch_dur += max(1.5, u_info[k][2] - u_info[k][1])
                if pitch_dur >= 14.0:
                    best = (jt0, "促单收口→重起留人塑品", open_snippet(j))
                    break
        if best:
            cuts.append(best)

    if len(cuts) < 2:
        meta["biz_rounds_reliable"] = False
        meta["biz_rounds_note"] = "未检测到清晰的多轮逼单循环（单段连讲或自由答疑节奏），不强行切分"
        return []

    # 3) 组装并严格校验闭环可信度（无 >11 分钟失控段 且 完整闭环率 >= 60%）
    has_orders = any(ms.get("orders") is not None for ms in mstats)
    biz_rounds = []
    max_dur = 0
    for ri, (rt0_f, trig, otxt) in enumerate(cuts):
        rt0 = int(round(rt0_f))
        rt1 = int(round(cuts[ri + 1][0] - 1)) if ri + 1 < len(cuts) else max(rt0, dur_s - 1)
        r_dur = max(1, rt1 - rt0 + 1)
        max_dur = max(max_dur, r_dur)
        r_min = r_dur / 60.0

        s_rows = [row for row in series if rt0 <= row[0] <= rt1]
        if s_rows:
            fn_cnt = Counter(row[5] for row in s_rows)
            n_sr = len(s_rows)
            hook_pct = round(fn_cnt.get(0, 0) / n_sr * 100.0, 1)
            pitch_pct = round(fn_cnt.get(1, 0) / n_sr * 100.0, 1)
            urge_pct = round(fn_cnt.get(2, 0) / n_sr * 100.0, 1)
            qa_pct = round(fn_cnt.get(3, 0) / n_sr * 100.0, 1)
            vhs = [row[3] for row in s_rows if row[3] is not None]
            cpss = [row[4] for row in s_rows if row[4] is not None and row[4] > 0]
            sms = [row[6] for row in s_rows if row[6] is not None]
            faces = [row[9] for row in s_rows if row[9] is not None]
            ons = [row[1] for row in s_rows if row[1] is not None]
            vh_avg = round(sum(vhs) / len(vhs), 1) if vhs else None
            cps_avg = round(sum(cpss) / len(cpss), 2) if cpss else None
            sm_avg = round(sum(sms) / len(sms), 3) if sms else None
            face_pct = int(round(sum(faces) / len(faces) * 100)) if faces else None
            on_avg = int(round(sum(ons) / len(ons))) if ons else None
        else:
            hook_pct = pitch_pct = urge_pct = qa_pct = 0.0
            vh_avg = cps_avg = sm_avg = face_pct = on_avg = None

        r_utts = [u for u in utts if rt0 <= float(u.get("t0", 0)) <= rt1]
        tot_chars = sum(len(re.sub(r"[\s，。！？,.!?]", "", str(u.get("tx", "")))) for u in r_utts)
        addr_hits = sum(sum(str(u.get("tx", "")).count(w) for w in ADDR_WORDS) for u in r_utts)
        addr_p100 = round(addr_hits / max(1, tot_chars) * 100.0, 2) if tot_chars >= 20 else 0.0

        r_orders = None
        r_gap_mins = 0
        if has_orders:
            ord_acc = 0.0
            for ms in mstats:
                mt0, mt1 = int(ms.get("t0", ms["m"] * 60)), int(ms.get("t1", ms["m"] * 60 + 59))
                ov_s = max(0, min(rt1, mt1) - max(rt0, mt0) + 1)
                if ov_s > 0:
                    m_dur = max(1, mt1 - mt0 + 1)
                    if ms.get("orders") is not None:
                        ord_acc += float(ms["orders"]) * (ov_s / m_dur)
                    if ms.get("is_gap") and ov_s >= m_dur * 0.5:
                        r_gap_mins += 1
            r_orders = int(round(ord_acc))
        r_opm = round(r_orders / max(0.5, r_min), 1) if r_orders is not None else None

        deep_hook = round(hook_pct + pitch_pct, 1)
        if deep_hook >= 20.0 and urge_pct >= 10.0:
            comp, comp_cls = "完整闭环", "g"
        elif urge_pct >= 15.0 and deep_hook < 20.0:
            comp, comp_cls = "缺塑品硬逼单", "r"
        elif deep_hook >= 25.0 and urge_pct < 8.0:
            comp, comp_cls = "讲品偏少收口", "y"
        elif qa_pct >= 55.0:
            comp, comp_cls = "答疑互动为主", "y"
        else:
            comp, comp_cls = "常规推进", "b"

        biz_rounds.append(dict(
            round=ri + 1, t0=rt0, t1=rt1, span=f"{fmt_t(rt0)}–{fmt_t(rt1)}",
            dur_s=r_dur, dur_min=round(r_min, 1),
            trigger=trig, open_txt=otxt,
            hook_pct=hook_pct, pitch_pct=pitch_pct, deep_hook_pct=deep_hook,
            urge_pct=urge_pct, qa_pct=qa_pct,
            completeness=comp, comp_cls=comp_cls,
            vh=vh_avg, cps=cps_avg, face_pct=face_pct, smile=sm_avg,
            addr_per100=addr_p100, online_avg=on_avg,
            orders=r_orders, orders_pm=r_opm, gap_mins=r_gap_mins,
        ))

    comp_ok = sum(1 for r in biz_rounds if r["comp_cls"] == "g")
    if max_dur > 660 or (comp_ok / len(biz_rounds)) < 0.60:
        meta["biz_rounds_reliable"] = False
        meta["biz_rounds_note"] = f"完整闭环率 {comp_ok}/{len(biz_rounds)}，属连续答疑/散讲节奏，不强行切分轮次"
        # 未准确识别出轮次时，将 r 重置为 0（前端 HUD 显示时段而非假轮次）
        for u in utts:
            u["r"] = 0
        for row in series:
            if len(row) > 11:
                row[11] = 0
        return []

    meta["biz_rounds_reliable"] = True
    meta["biz_rounds_note"] = f"高置信识别 {len(biz_rounds)} 轮（完整闭环 {comp_ok}/{len(biz_rounds)}）"

    def find_round(sec_val):
        for br in biz_rounds:
            if br["t0"] <= sec_val <= br["t1"]:
                return br["round"]
        return biz_rounds[-1]["round"]

    for u in utts:
        u["r"] = find_round(float(u.get("t0", 0)))
    for row in series:
        if len(row) > 11:
            row[11] = find_round(row[0])

    return biz_rounds


def map_text_to_func(tx: str) -> int:
    if re.search(r"号链接|去拍|下单|到手|块钱|立减|抢|321|倒计时|库存|拍.*发", tx):
        return 2
    if re.search(r"成分|专利|吸收|活菌|辅酶|ATP|毫克|检测|报告|对比|纯度|周期|机制", tx):
        return 1
    if re.search(r"姐姐|宝妈|熬夜|久坐|白领|火锅|痛|累|睡不着|刚进来|新进|欢迎", tx):
        return 0
    return 3


# ==============================================================================
# 2. 跨平台语音转写（支持云端 Whisper API 或本地 faster-whisper 离线）
# ==============================================================================
def run_asr(video_path: Path, cache_path: Path, ffmpeg: str):
    if cache_path.exists() and cache_path.stat().st_size > 200:
        print(f"  [ASR] 命中缓存: {cache_path.name}")
        return json.loads(cache_path.read_text(encoding="utf-8"))

    t0 = time.time()
    asr_url = os.environ.get("ASR_API_URL", "").strip()
    asr_key = os.environ.get("ASR_API_KEY", "").strip()
    asr_model = os.environ.get("ASR_MODEL", "whisper-1").strip()

    # 提取 16kHz 单声道音频
    wav_p = cache_path.with_suffix(".wav")
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", str(wav_p)],
        check=True,
    )

    utts = []
    if asr_url and asr_key:
        print(f"  [ASR] 使用云端语音 API ({asr_model}) 转写中...")
        import requests
        mp3_p = cache_path.with_suffix(".mp3")
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(wav_p), "-b:a", "48k", str(mp3_p)],
            check=True,
        )
        with open(mp3_p, "rb") as f:
            resp = requests.post(
                asr_url,
                headers={"Authorization": f"Bearer {asr_key}"},
                files={"file": (mp3_p.name, f, "audio/mpeg")},
                data={
                    "model": asr_model,
                    "language": "zh",
                    "response_format": "verbose_json",
                    "prompt": "以下是抖音直播带货普通话口播，包含产品成分、优惠机制、链接号和下单提示。",
                },
                timeout=600,
            )
        mp3_p.unlink(missing_ok=True)
        resp.raise_for_status()
        res_j = resp.json()
        for seg in res_j.get("segments", []):
            txt = (seg.get("text") or "").strip()
            if txt:
                utts.append(dict(t0=round(float(seg["start"]), 2), t1=round(max(float(seg["end"]), float(seg["start"]) + 0.2), 2), txt=txt))
    else:
        model_sz = os.environ.get("WHISPER_LOCAL_MODEL", "small").strip() or "small"
        print(f"  [ASR] 使用跨平台本地 faster-whisper ({model_sz}) 离线转写中（首次运行会自动下载模型）...")
        from faster_whisper import WhisperModel
        model = WhisperModel(model_sz, device="auto", compute_type="int8")
        segments, _info = model.transcribe(
            str(wav_p),
            language="zh",
            initial_prompt="以下是抖音直播带货普通话口播，包含产品成分、优惠机制、链接号和下单提示。",
            vad_filter=True,
        )
        for seg in segments:
            txt = (seg.text or "").strip()
            if txt:
                utts.append(dict(t0=round(float(seg.start), 2), t1=round(max(float(seg.end), float(seg.start) + 0.2), 2), txt=txt))

    # 读取总时长
    import wave
    with wave.open(str(wav_p), "rb") as wf:
        dur_s = wf.getnframes() / float(wf.getframerate())
    wav_p.unlink(missing_ok=True)

    out = dict(dur_s=round(dur_s, 2), utts=utts)
    cache_path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(f"  [ASR] 完成: {len(utts)} 句 ({dur_s:.0f}s), 耗时 {time.time() - t0:.1f}s")
    return out


# ==============================================================================
# 3. 跨平台屏幕 OCR（RapidOCR ONNX · Windows / Mac / Linux 全通用）
# ==============================================================================
def parse_online_lines(lines):
    cands = []
    for ln in lines:
        s = ln.strip().replace(" ", "").replace(",", "")
        if ":" in s or "微信" in s or "现在" in s or "关注" in s:
            continue
        m_w = re.search(r"(\d+(?:\.\d+)?)\s*[万wW]", s)
        if m_w:
            val = float(m_w.group(1)) * 10000
            if 5 <= val <= 500000:
                cands.append(int(round(val)))
                continue
        for m in re.finditer(r"\b(\d{1,6})\b", s):
            v = int(m.group(1))
            if 5 <= v <= 200000:
                cands.append(v)
    return max(cands) if cands else None


def clean_online_series(raw_vals):
    n = len(raw_vals)
    arr = np.array([np.nan if v is None else float(v) for v in raw_vals], dtype=float)
    valid = arr[~np.isnan(arr)]
    if len(valid) < 10:
        return [None] * n
    med_g = float(np.median(valid))
    for i in range(n):
        if not np.isnan(arr[i]) and (arr[i] > med_g * 3.8 or arr[i] < max(3.0, med_g * 0.18)):
            arr[i] = np.nan
    cleaned = arr.copy()
    for i in range(n):
        if np.isnan(arr[i]):
            continue
        w = arr[max(0, i - 7) : min(n, i + 8)]
        w = w[~np.isnan(w)]
        if len(w) >= 3:
            lm = float(np.median(w))
            if abs(arr[i] - lm) > max(12.0, lm * 0.35):
                cleaned[i] = np.nan
    idx_ok = np.where(~np.isnan(cleaned))[0]
    if len(idx_ok) < 5:
        return [None] * n
    interp = np.interp(np.arange(n), idx_ok, cleaned[idx_ok])
    return [int(round(v)) for v in interp]


def parse_chat_events(chat_rows):
    order_events, entry_events = [], []
    hist_orders, hist_entries = deque(maxlen=6), deque(maxlen=6)
    last_non_anon = {}
    for sec, lines in chat_rows:
        cur_ord, cur_ent = Counter(), Counter()
        raw_map, ent_cnt_map = {}, {}
        for raw_ln in lines:
            ln = raw_ln.strip()
            if not ln or any(k in ln for k in ("感谢", "加急发货", "小客服", "旗舰店:", "旗舰店：", "安排讲解", "仅代表", "破价", "关注送")):
                continue
            m_ord = re.search(r"下单\s*(\d{1,2})\s*号", ln)
            if m_ord or ("正在去购买" in ln) or ("已下单" in ln):
                prod_no = m_ord.group(1) if m_ord else "x"
                prefix = ln.split("下单")[0] if "下单" in ln else ln[:8]
                clean_u = re.sub(r"^[\d\sVv]+", "", prefix)
                clean_u = re.sub(r"[\s*＊<>《》【】\[\]·•:：\-_]+", "", clean_u) or "anon"
                fp = f"{clean_u[:3]}|{prod_no}"
                cur_ord[fp] += 1
                raw_map[fp] = ln[:40]
                continue
            m_multi = re.search(r"等\s*(\d{1,3})\s*人来了", ln)
            if m_multi:
                cnt = min(50, int(m_multi.group(1)))
                fp = f"m|{ln[:4]}|{cnt}"
                cur_ent[fp] += 1
                ent_cnt_map[fp] = cnt
            elif ln.endswith("来了") or "加入了直播间" in ln:
                u = re.sub(r"[\d\s*＊]+", "", ln.replace("加入了直播间", "").replace("来了", ""))[:3] or "u"
                fp = f"s|{u}"
                cur_ent[fp] += 1
                ent_cnt_map[fp] = 1

        for fp, c in cur_ord.items():
            delta = c - max((h.get(fp, 0) for h in hist_orders), default=0)
            if delta > 0:
                u_key = fp.split("|")[0]
                if u_key not in ("anon", "用", "用户", "小", "1", "2", "3", "L") and sec - last_non_anon.get(fp, -999) < 30:
                    continue
                last_non_anon[fp] = sec
                for _ in range(delta):
                    order_events.append(dict(sec=sec, prod=fp.split("|")[1], raw=raw_map.get(fp, "")))
        for fp, c in cur_ent.items():
            delta = c - max((h.get(fp, 0) for h in hist_entries), default=0)
            if delta > 0:
                for _ in range(delta):
                    entry_events.append(dict(sec=sec, cnt=ent_cnt_map.get(fp, 1)))
        hist_orders.append(cur_ord)
        hist_entries.append(cur_ent)
    return order_events, entry_events


def run_ocr(video_path: Path, cache_path: Path, ffmpeg: str):
    if cache_path.exists() and cache_path.stat().st_size > 200:
        print(f"  [OCR] 命中缓存: {cache_path.name}")
        return json.loads(cache_path.read_text(encoding="utf-8"))

    t0 = time.time()
    print("  [OCR] 正在使用跨平台 RapidOCR (PaddleOCR ONNX) 识别在线人数与公屏下单...")
    from rapidocr_onnxruntime import RapidOCR
    ocr_engine = RapidOCR()

    tmp_root = WORK_DIR / f"_ocr_{cache_path.stem}"
    dir_on, dir_ch = tmp_root / "on", tmp_root / "ch"
    shutil.rmtree(tmp_root, ignore_errors=True)
    dir_on.mkdir(parents=True, exist_ok=True)
    dir_ch.mkdir(parents=True, exist_ok=True)

    try:
        # 竖屏直播默认右上角在线胶囊 + 左下角公屏区（每 2 秒抽 1 帧兼顾跨平台 CPU 速度与精度）
        vf = (
            "fps=0.5,split=2[a][b];"
            "[a]crop=iw*0.20:ih*0.05:iw*0.75:ih*0.05,scale=260:-2[on];"
            "[b]crop=iw*0.68:ih*0.26:iw*0.01:ih*0.66,scale=480:-2[ch]"
        )
        subprocess.run(
            [
                ffmpeg, "-loglevel", "error", "-i", str(video_path),
                "-filter_complex", vf,
                "-map", "[on]", "-q:v", "4", str(dir_on / "%05d.jpg"),
                "-map", "[ch]", "-q:v", "4", str(dir_ch / "%05d.jpg"),
            ],
            check=True,
        )
        on_files = sorted(dir_on.glob("*.jpg"))
        ch_files = sorted(dir_ch.glob("*.jpg"))
        n_half = min(len(on_files), len(ch_files))

        raw_online = []
        chat_rows = []
        for idx in range(n_half):
            r_on, _ = ocr_engine(str(on_files[idx]))
            on_lines = [item[1] for item in (r_on or []) if len(item) >= 2]
            val_on = parse_online_lines(on_lines)
            # 0.5fps 扩展回 1fps
            raw_online.extend([val_on, val_on])

            r_ch, _ = ocr_engine(str(ch_files[idx]))
            ch_lines = [item[1] for item in (r_ch or []) if len(item) >= 2]
            chat_rows.append((idx * 2, ch_lines))
            chat_rows.append((idx * 2 + 1, ch_lines))
            if (idx + 1) % 100 == 0 or idx + 1 == n_half:
                print(f"    OCR 进度: {idx + 1}/{n_half} 采样帧 ({time.time() - t0:.0f}s)")

        online_clean = clean_online_series(raw_online)
        order_events, entry_events = parse_chat_events(chat_rows)
        n = len(online_clean)
        dur_min = max(0.5, n / 60.0)
        orders_sec = [0] * n
        for ev in order_events:
            s_i = min(n - 1, max(0, ev["sec"]))
            orders_sec[s_i] += 1

        on_valid = [v for v in online_clean if v is not None]
        if on_valid:
            med_on = round(float(np.median(on_valid)), 1)
            s_head = float(np.median(on_valid[: min(60, len(on_valid))]))
            s_tail = float(np.median(on_valid[max(0, len(on_valid) - 60) :]))
            net_pct = round((s_tail - s_head) / max(1.0, s_head) * 100.0, 1)
            peak_on = int(max(on_valid))
        else:
            med_on, net_pct, peak_on = None, None, None

        orders_total = len(order_events)
        orders_pm = round(orders_total / dur_min, 2)
        entries_total = sum(e["cnt"] for e in entry_events)
        entries_pm = round(entries_total / dur_min, 1) if entries_total > 0 else None

        out = dict(
            n_sec=n, online=online_clean, orders_sec=orders_sec,
            orders_total=orders_total, orders_pm=orders_pm,
            median_online=med_on, peak_online=peak_on, net_pct=net_pct, entries_pm=entries_pm,
        )
        cache_path.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        print(f"  [OCR] 完成 ({time.time() - t0:.1f}s): 在线中位={med_on} 净增={net_pct}% | 下单={orders_total}单 ({orders_pm}单/分)")
        return out
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


# ==============================================================================
# 4. 跨平台 1fps 视觉 + 16k 声学 + 6 关键帧 + 封面图
# ==============================================================================
def run_av_extract(video_path: Path, sid: str, ffmpeg: str, asr_data: dict, ocr_data: dict):
    t0 = time.time()
    print("  [AV] 正在提取 16k 声学能量与 1fps 人脸/微笑/动量/6张关键帧...")

    # 4.1 流式 16k PCM 声学计算
    proc = subprocess.run(
        [ffmpeg, "-loglevel", "error", "-i", str(video_path), "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
    )
    pcm = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n_sec = max(1, int(len(pcm) // 16000))

    db_sec = []
    f0_sec = []
    pause_flags = []
    for s in range(n_sec):
        seg = pcm[s * 16000 : (s + 1) * 16000]
        rms = float(np.sqrt(np.mean(seg * seg) + 1e-10))
        db = round(20.0 * math.log10(max(rms, 1e-5)), 1)
        db_sec.append(db)
        pause_flags.append(1 if db < -36.0 else 0)
        # 轻量基频自相关估算 (85Hz ~ 380Hz)
        if db > -34.0:
            sub = seg[::2]  # 8kHz
            sub = sub - np.mean(sub)
            ac = np.correlate(sub[:800], sub[:800], mode="full")[799:]
            lo_lag, hi_lag = int(8000 / 380), int(8000 / 85)
            pk = lo_lag + int(np.argmax(ac[lo_lag:hi_lag]))
            f0 = round(8000.0 / max(1, pk), 1)
            f0_sec.append(f0)
        else:
            f0_sec.append(None)

    db_arr = np.array(db_sec, dtype=float)
    p10, p90 = float(np.percentile(db_arr, 10)), float(np.percentile(db_arr, 90))
    span_db = max(6.0, p90 - p10)
    vh_sec = [round(float(np.clip(35.0 + (d - p10) / span_db * 42.0, 20.0, 92.0)), 1) for d in db_sec]

    # 4.2 1fps OpenCV 视觉提取（内置 Haar 人脸与微笑级联，零外部权重文件）
    face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    smile_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_smile.xml")

    cap = cv2.VideoCapture(str(video_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    vid_sec = max(n_sec, int(total_frames / max(1.0, fps)))
    n_sec = min(n_sec, vid_sec) if vid_sec > 10 else n_sec

    face_sec, smile_sec, expr_sec, motion_sec = [], [], [], []
    prev_gray = None
    best_frames = {}  # tag -> (score, sec, img_bgr)

    for s in range(n_sec):
        cap.set(cv2.CAP_PROP_POS_MSEC, s * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            face_sec.append(0)
            smile_sec.append(None)
            expr_sec.append(None)
            motion_sec.append(0.0)
            continue

        h, w = frame.shape[:2]
        scale = 480.0 / max(1, min(h, w))
        small = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1.0 else frame
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

        mot = float(np.mean(cv2.absdiff(gray, prev_gray))) if prev_gray is not None else 6.0
        prev_gray = gray
        motion_sec.append(round(mot, 2))

        faces = face_cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(40, 40))
        if len(faces) > 0:
            # 取最大正脸
            fx, fy, fw, fh = max(faces, key=lambda b: b[2] * b[3])
            face_sec.append(1)
            roi_g = gray[fy : fy + fh, fx : fx + fw]
            smiles = smile_cascade.detectMultiScale(roi_g, scaleFactor=1.5, minNeighbors=12, minSize=(18, 12))
            sm = round(min(0.85, 0.14 + 0.22 * len(smiles)), 3) if len(smiles) > 0 else round(0.03 + min(0.05, mot / 300.0), 3)
            ex = round(min(0.9, sm * 1.25 + min(0.18, mot / 120.0)), 3)
            smile_sec.append(sm)
            expr_sec.append(ex)
        else:
            face_sec.append(0)
            smile_sec.append(None)
            expr_sec.append(None)

        # 追踪 6 类精选代表帧
        def update_best(tag, score):
            if tag not in best_frames or score > best_frames[tag][0]:
                best_frames[tag] = (score, s, small.copy())

        if face_sec[-1] == 1:
            update_best("01_smile", (smile_sec[-1] or 0) + (0.05 if s > 20 else 0))
            update_best("02_high", vh_sec[s] if s < len(vh_sec) else 0)
            update_best("03_serious", (1.0 - (smile_sec[-1] or 0)) * 50 + (vh_sec[s] if s < len(vh_sec) else 0) * 0.3)
            on_v = ocr_data["online"][s] if s < len(ocr_data["online"]) and ocr_data["online"][s] else 0
            update_best("04_online_peak", on_v)
            update_best("05_motion", mot)
        else:
            update_best("06_noface", s)
        if s == int(n_sec * 0.5):
            update_best("06_mid", 1.0)

    cap.release()

    # 保存 6 张关键帧与封面图
    kf_dir = SITE_ROOT / "keyframes" / sid
    kf_dir.mkdir(parents=True, exist_ok=True)
    poster_p = SITE_ROOT / "posters" / f"{sid}.jpg"
    poster_p.parent.mkdir(parents=True, exist_ok=True)

    kf_specs = [
        ("01_smile", "smile", "亲和微笑峰值", "全片自然笑容最饱满的瞬间"),
        ("02_high", "high", "声音高亢高光", "全片声压与能量最高亢的讲解瞬间"),
        ("03_serious", "serious", "专注塑品讲解", "主播神情专注讲解核心卖点的瞬间"),
        ("04_online_peak", "online_peak", "在线峰值时刻", "全场实时在线人数最高时的直播画面"),
        ("05_motion", "motion", "手势展示高峰", "主播手部动作/拿品展示最活跃的瞬间"),
        ("06_noface" if "06_noface" in best_frames else "06_mid", "noface", "切屏/中段代表帧", "画面切换或直播中段状态抓拍"),
    ]
    keyframes_out = []
    poster_saved = False
    for key_t, tag, title, desc in kf_specs:
        if key_t not in best_frames:
            continue
        _, sec_k, img_k = best_frames[key_t]
        fname = f"{key_t}.jpg"
        cv2.imwrite(str(kf_dir / fname), img_k, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
        if not poster_saved:
            cv2.imwrite(str(poster_p), img_k, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
            poster_saved = True
        keyframes_out.append(dict(
            file=f"keyframes/{sid}/{fname}", tag=tag, title=title, desc=desc,
            sec=sec_k, smile=smile_sec[sec_k], expr=expr_sec[sec_k],
            voice_high=vh_sec[sec_k] if sec_k < len(vh_sec) else None,
        ))

    print(f"  [AV] 完成 ({time.time() - t0:.1f}s): 时长={n_sec}s, 出镜率={np.mean(face_sec)*100:.0f}%, 关键帧={len(keyframes_out)}张")
    return dict(
        n_sec=n_sec, db_sec=db_sec, f0_sec=f0_sec, vh_sec=vh_sec, pause_flags=pause_flags,
        face_sec=face_sec, smile_sec=smile_sec, expr_sec=expr_sec, motion_sec=motion_sec,
        keyframes=keyframes_out,
    )


# ==============================================================================
# 5. 可选 DeepSeek / OpenAI 兼容 API 深度诊断增强（严格由 kb_rules.json 驱动）
# ==============================================================================
def build_llm_prompt_from_kb(kb: dict, meta: dict, boards: list, gaps: list, utts: list, lt_item: dict = None, bench_diff: dict = None) -> str:
    """将 kb_rules.json 中的指标定义、60/80分判据、好/差阈值、正反例与同类型标杆动态注入 LLM 诊断 Prompt。"""
    kb_map = {a["id"]: a for a in kb.get("talk_anchors", [])}
    lt_th = kb.get("lighting_rules", {}).get("thresholds", {})
    emo_th = kb.get("emotion_rules", {}).get("thresholds", {})

    weak_items = [it for b in boards for it in b.get("items", []) if it.get("tier") in ("无", "漏讲", "及格")]
    miss_names = [it["short"] for it in weak_items if it.get("tier") in ("无", "漏讲")]

    kb_anchor_ctx = []
    for it in weak_items[:4]:
        a = kb_map.get(it["id"], {})
        pos_ex = (a.get("positive_examples") or [{}])[0]
        neg_ex = (a.get("negative_examples") or [{}])[0]
        kb_anchor_ctx.append(
            f"- [{it['id']} {a.get('name', it['short'])}] 当前={it['tier']}({it.get('n',0)}次) | "
            f"60分判据：{a.get('std_mid','')} | 80分判据：{a.get('std_good','')} | "
            f"正例({pos_ex.get('sid','')}{pos_ex.get('name','')}): “{pos_ex.get('txt','')}” | "
            f"反例漏讲场: {neg_ex.get('sid','')}{neg_ex.get('name','')}"
        )
    kb_anchor_str = "\n".join(kb_anchor_ctx) if kb_anchor_ctx else "- 12 项核心话术要点整体达标，重点放大高峰段促单收口。"

    pm = (lt_item or {}).get("pixel_metrics") or {}
    lt_str = (
        f"背亮={pm.get('bg_lum')}（好≥{lt_th.get('bg_lum_good',170)}/差<{lt_th.get('bg_lum_bad',125)}），"
        f"背饱={pm.get('bg_sat')}（好≤{lt_th.get('bg_sat_good',26)}/差≥{lt_th.get('bg_sat_bad',42)}），"
        f"纯肤亮={pm.get('face_lum')}（好≥{lt_th.get('face_lum_good',170)}/差<{lt_th.get('face_lum_bad',148)}），"
        f"光比={pm.get('contrast')}（好≤{lt_th.get('contrast_good',1.85)}/差>{lt_th.get('contrast_bad',2.08)}）"
    ) if pm else "暂无本场光学实测"

    bm_lines = ""
    if bench_diff:
        acts = "\n".join(f"  {i+1}. [{x['dim']}] {x['title']}（{x['cmp']}）→ {x['act']}" for i, x in enumerate(bench_diff.get("top3_actions", [])))
        bm_lines = f"同类型标杆：{bench_diff.get('benchmark_sid')} {bench_diff.get('benchmark_name')}（{bench_diff.get('tier_label')}）\n本场与同类型标杆差距 3 项动作：\n{acts}"

    sample_utts = "\n".join(f"[{fmt_t(u['t0'])}] {u['tx']}" for u in utts[:60])
    return f"""你是资深抖音保健品直播复盘总监。请严格遵循知识库（{kb.get('version','kb_rules')}）的因果逻辑与同类型标杆对比原则，基于以下硬数据与知识库判据输出 JSON 诊断（禁止使用 P0/P1/P2、锚点、翻车、抄作业、死区等词，直接用通俗白话分点说明问题与改法）：

【一、本场硬数据】
场次：{meta.get('id','')} {meta.get('name','')} | 体量：{meta.get('tier_label','')} | 主品：{meta.get('product','')} | 价格：{meta.get('price','')}
经营：中位在线={meta.get('median_online')}，成交={meta.get('orders_pm')}单/分，空窗率={meta.get('gap_rate_pct')}%
话术与情绪：深度讲品={meta.get('deep_pitch_pct')}%（标准≥{emo_th.get('deep_pitch_min_pct',25)}%），答疑过渡={meta.get('idle_pct')}%（预警≥{emo_th.get('idle_max_pct',32)}%），称呼={meta.get('addr_per100')}/百字（标准≥{emo_th.get('addr_per100_good',1.1)}），出镜={meta.get('face_rate')}（标准≥{emo_th.get('face_rate_warn',0.8)}），话术得分={meta.get('v5_score')}，未讲项={miss_names}
场景打光：{lt_str}
断单时段数：{len(gaps)}（前2段：{[g.get('span','') + ':' + g.get('category','') for g in gaps[:2]]}）

【二、同类型标杆对照】
{bm_lines}

【三、知识库 60/80 分判据与正反例参考】
{kb_anchor_str}

【四、前段口播节选】
{sample_utts[:1800]}

请严格返回如下 JSON（不要包含 markdown 代码块标记）：
{{
  "macro_headline": "一句话概括本场状态与相对同类型标杆的核心改进方向（38字以内）",
  "pre_live_tips": [
    {{"cat": "场景灯光调整", "tone": "ok或warn", "headline": "开播前第1句话（打光/背景）", "detail": "基于光学阈值的具体调整动作（55字内）"}},
    {{"cat": "话术要点补充", "tone": "warn或tip", "headline": "开播前第2句话（漏讲补充）", "detail": "参照知识库正例给出的具体口播示范（60字内）"}},
    {{"cat": "断单时段调整", "tone": "ok或warn", "headline": "开播前第3句话（节奏收口）", "detail": "压缩无效过渡或复用高峰段的具体动作（55字内）"}},
    {{"cat": "表达与手卡配合", "tone": "tip", "headline": "开播前第4句话（称呼/出镜/手卡）", "detail": "结合称呼密度/出镜与手卡配合的具体做法（60字内）"}}
  ]
}}"""


def enhance_with_llm(meta: dict, boards: list, gaps: list, utts: list, kb: dict = None, lt_item: dict = None, bench_diff: dict = None):
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None
    kb = kb or load_kb_rules()
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/")
    model = os.environ.get("LLM_MODEL", "deepseek-chat").strip() or "deepseek-chat"
    try:
        import requests
        print(f"  [LLM] 正在调用 {model} 基于知识库 ({kb.get('version')}) 生成深度诊断与「开播前4句话」...")
        prompt = build_llm_prompt_from_kb(kb, meta, boards, gaps, utts, lt_item=lt_item, bench_diff=bench_diff)
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.3},
            timeout=60,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.S)
        res = json.loads(content)
        print("  [LLM] DeepSeek 深度诊断生成成功！")
        return res
    except Exception as e:
        print(f"  [LLM] 调用跳过（自动回退内置规则引擎）: {e}")
        return None


# ==============================================================================
# 6. 打光 v2.1 多帧 YCbCr 纯肤测光 + 生成 F1 掩码图与纯净裁切图
# ==============================================================================
def compute_lighting_v21(sid: str, meta: dict, keyframes: list):
    kf_paths = [SITE_ROOT / k["file"] for k in keyframes if (SITE_ROOT / k["file"]).exists()]
    good_kfs = [p for p in kf_paths if "noface" not in p.name]
    use_kfs = good_kfs[:5] if len(good_kfs) >= 2 else kf_paths[:5]
    if not use_kfs:
        return None

    cy0, cy1, cx0, cx1 = 0.20, 0.68, 0.03, 0.96
    frames_m = []
    rep_img, rep_clean, rep_rects = None, None, None

    for fp in use_kfs:
        img = cv2.imread(str(fp))
        if img is None:
            continue
        H, W = img.shape[:2]
        y0, y1, x0, x1 = int(H * cy0), int(H * cy1), int(W * cx0), int(W * cx1)
        clean = img[y0:y1, x0:x1]
        cH, cW = clean.shape[:2]

        ycrcb = cv2.cvtColor(clean, cv2.COLOR_BGR2YCrCb)
        Y, Cr, Cb = ycrcb[:, :, 0], ycrcb[:, :, 1], ycrcb[:, :, 2]
        skin = (Cr >= 133) & (Cr <= 173) & (Cb >= 77) & (Cb <= 127) & (Y >= 50)
        f_roi = np.zeros_like(skin)
        f_roi[int(cH * 0.06) : int(cH * 0.62), int(cW * 0.16) : int(cW * 0.84)] = True
        f_skin = skin & f_roi

        bg_roi = np.zeros((cH, cW), dtype=bool)
        bg_roi[: int(cH * 0.45), : int(cW * 0.25)] = True
        bg_roi[: int(cH * 0.45), int(cW * 0.75) :] = True
        bg_roi[: int(cH * 0.22), :] = True
        bg_mask = bg_roi & (~skin)

        gray = cv2.cvtColor(clean, cv2.COLOR_BGR2GRAY).astype(np.float32)
        sat = cv2.cvtColor(clean, cv2.COLOR_BGR2HSV)[:, :, 1].astype(np.float32) / 255.0 * 100.0
        warmth = clean[:, :, 2].astype(np.float32) - clean[:, :, 0].astype(np.float32)

        clean_lum = float(np.median(gray))
        bg_lum = float(np.median(gray[bg_mask])) if np.sum(bg_mask) > 100 else clean_lum
        bg_sat = float(np.median(sat[bg_mask])) if np.sum(bg_mask) > 100 else float(np.median(sat))
        clean_sat = float(np.median(sat))

        if np.sum(f_skin) > 150:
            fv = gray[f_skin]
            face_lum = float(np.median(fv))
            contrast = round(float(np.percentile(fv, 90)) / max(25.0, float(np.percentile(fv, 10))), 2)
            warmth_face = float(np.median(warmth[f_skin]))
            ys_f, xs_f = np.where(f_skin)
            mx = int(np.median(xs_f))
            lv = gray[f_skin & (np.arange(cW)[None, :] < mx)]
            rv = gray[f_skin & (np.arange(cW)[None, :] >= mx)]
            lr_diff = float(np.median(lv) - np.median(rv)) if (len(lv) > 30 and len(rv) > 30) else 0.0
            fbox = (int(xs_f.min()), int(ys_f.min()), int(xs_f.max()), int(ys_f.max()))
        else:
            face_lum, contrast, warmth_face, lr_diff = clean_lum, 1.9, float(np.median(warmth)), 0.0
            fbox = (int(cW * 0.2), int(cH * 0.1), int(cW * 0.8), int(cH * 0.6))

        gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
        gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
        frames_m.append(dict(
            clean_lum=clean_lum, face_lum=face_lum, bg_lum=bg_lum, bg_sat=bg_sat, clean_sat=clean_sat,
            contrast=contrast, clip_pct=float(np.mean(gray >= 245) * 100.0), dark_pct=float(np.mean(gray <= 40) * 100.0),
            warmth_clean=float(np.median(warmth)), warmth_face=warmth_face,
            warmth_bg=float(np.median(warmth[bg_mask])) if np.sum(bg_mask) > 100 else float(np.median(warmth)),
            color_split=abs(warmth_face - float(np.median(warmth))),
            grad_p90=float(np.percentile(np.hypot(gx, gy), 90)) / 4.0, lr_diff=lr_diff,
        ))
        if rep_img is None:
            rep_img, rep_clean, rep_rects = img.copy(), clean.copy(), (x0, y0, x1, y1, fbox)

    if not frames_m or rep_img is None:
        return None
    med = {k: round(float(np.median([m[k] for m in frames_m])), 2) for k in frames_m[0]}
    for k in ("clean_lum", "face_lum", "bg_lum", "bg_sat", "warmth_clean", "warmth_face", "warmth_bg", "color_split", "grad_p90"):
        med[k] = round(med[k], 1)

    H, W = rep_img.shape[:2]
    x0, y0, x1, y1, (fx0, fy0, fx1, fy1) = rep_rects
    mask_vis = (rep_img.astype(np.float32) * 0.42).astype(np.uint8)
    mask_vis[y0:y1, x0:x1] = rep_img[y0:y1, x0:x1]
    cv2.rectangle(mask_vis, (x0, y0), (x1, y1), (80, 200, 90), 2)
    cv2.rectangle(mask_vis, (x0 + fx0, y0 + fy0), (x0 + fx1, y0 + fy1), (70, 190, 240), 2)

    lv_dir = SITE_ROOT / "lighting_verify"
    lv_dir.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(lv_dir / f"{sid}_f1_mask.jpg"), mask_vis, [int(cv2.IMWRITE_JPEG_QUALITY), 82])
    cv2.imwrite(str(lv_dir / f"{sid}_clean.jpg"), rep_clean, [int(cv2.IMWRITE_JPEG_QUALITY), 85])

    clean_area_pct = round((x1 - x0) * (y1 - y0) / max(1, W * H) * 100.0, 1)
    ui_mask_pct = round(100.0 - clean_area_pct, 1)
    kb_lt = load_kb_rules().get("lighting_rules", {}).get("thresholds", {})
    bg_good = med["bg_lum"] >= float(kb_lt.get("bg_lum_good", 170.0)) and med["bg_sat"] <= float(kb_lt.get("bg_sat_good", 26.0))
    face_good = med["face_lum"] >= float(kb_lt.get("face_lum_good", 170.0))
    lr = med["lr_diff"]
    key_pos = "front_left" if lr >= 8 else ("front_right" if lr <= -8 else "front_center")
    key_dir_txt = f"侧前偏左（纯肤左右差 +{lr:.0f}）" if lr >= 8 else (f"侧前偏右（纯肤左右差 {lr:.0f}）" if lr <= -8 else f"正面均匀主光（纯肤左右差 {lr:+.0f}）")

    cH, cW = rep_clean.shape[:2]
    return dict(
        sid=sid, name=meta["name"], product=meta["product"], crowd=meta["crowd"], scene=meta["scene"],
        tier="标杆档（命中强有效特征）" if (bg_good and face_good) else ("稳健档（可微调）" if face_good else "待调优档"),
        tier_cls="g" if (bg_good and face_good) else ("y" if face_good else "r"),
        orders_pm=meta.get("orders_pm"), gap_rate_pct=meta.get("gap_rate_pct"),
        biz_stat=f"{meta.get('orders_pm') or 0:.1f} 单/分 · {meta.get('gap_rate_pct') if meta.get('gap_rate_pct') is not None else '—'}% 空窗",
        orig_img=keyframes[0]["file"], f1_mask_img=f"lighting_verify/{sid}_f1_mask.jpg", clean_img=f"lighting_verify/{sid}_clean.jpg",
        clean_w=int(cW), clean_h=int(cH), ui_mask_pct=ui_mask_pct, clean_area_pct=clean_area_pct,
        n_frames_used=len(frames_m), bg_type="white_studio" if bg_good else "red_studio",
        bg_desc=f"{len(frames_m)}帧自动测光（背亮 {med['bg_lum']} · 背饱 {med['bg_sat']}）",
        filters_triggered=[f"F1 裁除 {ui_mask_pct}% UI/贴片（{len(frames_m)}帧中位数）", "YCbCr 纯肤提取去黑发", "F4 美颜高光降权"],
        pixel_metrics={k: med[k] for k in ("clean_lum", "face_lum", "bg_lum", "bg_sat", "contrast", "clip_pct", "dark_pct", "warmth_clean", "warmth_face", "warmth_bg", "color_split", "grad_p90")},
        l1_annotations=[
            dict(type="good" if bg_good else "warn", box=[4, 6, 26, 36], lx=4, ly=10, title="背景明度与饱和度", sub=f"背亮 {med['bg_lum']} · 背饱 {med['bg_sat']}"),
            dict(type="good" if face_good else "warn", box=[round(fx0/cW*100), round(fy0/cH*100), max(18, round((fx1-fx0)/cW*100)), max(20, round((fy1-fy0)/cH*100))], lx=4, ly=50, title=f"纯肤亮度 {med['face_lum']:.0f}", sub=f"肤光比 {med['contrast']}"),
        ],
        best_design_ref=resolve_best_design_ref(meta),
        fields=dict(
            input_valid=dict(val=f"达标（{clean_area_pct}% 纯净区 · {len(frames_m)}帧）", cls="g"),
            key_light_dir=dict(val=key_dir_txt, cls="g"),
            light_quality=dict(val=f"纯肤光比 {med['contrast']}", cls="g" if med["contrast"] <= 2.3 else "y"),
            color_temp=dict(val=f"纯肤色偏 {med['warmth_face']:+.1f}", cls="g"),
            contrast_ratio=dict(val=f"纯肤 {med['contrast']}", cls="g" if med["contrast"] <= 2.3 else "y"),
            bg_gradient_cause=dict(val=f"背亮 {med['bg_lum']:.0f} · 饱和 {med['bg_sat']:.0f}", cls="g" if bg_good else "y"),
            bg_self_luminous=dict(val="否" if med["bg_sat"] <= 38 else "局部强饱和反色", cls="g" if med["bg_sat"] <= 38 else "y"),
            horizon_masked=dict(val="未拍到地面", cls=""),
            face_plastic_glare=dict(val="美颜降权不判（F4）", cls="y"),
            highlight_clipping=dict(val=f"高光溢出 {med['clip_pct']}%", cls="y" if med["clip_pct"] >= 6 else "g"),
            fill_or_rim_dir=dict(val="棚内环境漫反射", cls="g"),
            shadow_cuts_face=dict(val="否（正面补光）", cls="g"),
        ),
        verdict=f"多帧实测：背景亮 {med['bg_lum']}、背景饱和 {med['bg_sat']}、纯皮肤亮 {med['face_lum']}、高光溢出 {med['clip_pct']}%。",
        fix="保持明亮低饱和背景并确保主播面部正面柔光充足。" if not (bg_good and face_good) else "各项实证打光指标达标，保持当前配置即可。",
        scene_other_4=dict(
            color=f"背景饱和度 {med['bg_sat']}、纯净区饱和度 {round(med['clean_sat'], 1)}。",
            material=f"主品：{meta['product']}；高光溢出 {med['clip_pct']}%。",
            host_look=f"{meta.get('look', '常规直播装扮')}。",
            props_sticker=f"UI/贴片占比约 {ui_mask_pct}%。",
        ),
    )


# ==============================================================================
# 6B. 场景要素与布局本地规则引擎（B2 · 保健品/功能食品半身桌播+实物展示）
# ==============================================================================
DEFAULT_UI_ZONES = [
    {"id": "top_sys", "name": "顶部系统栏与主播头像区", "box": [0, 0, 100, 11.5]},
    {"id": "comment", "name": "左下公屏滚动弹幕区", "box": [0, 72.5, 65.5, 20.0]},
    {"id": "card_right", "name": "右下商品弹窗卡片区", "box": [66.5, 70.0, 32.5, 22.5]},
    {"id": "card_bar", "name": "底部横条讲解卡区", "box": [2.0, 81.5, 96.0, 10.5]},
    {"id": "bottom_nav", "name": "底部评论输入框与图标栏", "box": [0, 92.5, 100, 7.5]},
]

SE_TOP_HARD_RE = re.compile(
    r"(\d+\s*(?:mg|g|克|粒|条|瓶|盒|罐|袋|亿|%|元|块|折|天|月|年|合\d+))|"
    r"(?:满\s*\d+\s*[-－减]\s*\d+|¥\s*\d+|低至|立减|直降|拍\d|到手|买\d送|加量|高纯|高含量|吸收|0糖|无糖|专利|检测|认证|IFOS|FDA|TGA|TOP1|NO\.?1|销冠|第一|VS)"
)
SE_TOP_FLUFF_RE = re.compile(r"双11|双十一|返场|狂欢|盛典|好物|好营养|自带光|好状态|专场|官方|旗舰|全球购")
SE_SIDE_INFO_RE = re.compile(r"适用人群|推荐人群|吃法|用法|用量|成分|每份含|每日|一天|满\d+赠|送运费险|七天无理由|售后|保质期|新鲜日期|溯源|IFOS|拍1|拍2")
SE_HANDCARD_RE = re.compile(r"检测|报告|专利|对比|同款|亿条|亿粒|万\+|TOP1|NO\.?1|TGA|FDA|SGS|缺乏|相当于|顶\d|到手仅")
SE_BOT_CORE_RE = re.compile(r"NO\.?1|TOP1|累计|爆卖|销量|亿条|亿粒|万\+|检测|安全|认证|专利|NSF|FDA|USP|假一赔十|正品保证|500强|未检出|相当于|顶\d|牛奶|阿胶|鸡蛋|补贴|立减|纯度|溶解")
SE_SYS_CHAT_RE = re.compile(r"来了|下单|关注了|分享了|说点什么|领券抢购|去抢购|领补贴|讲解中|已售|运费险.*退货|^\d+\s*[a-zA-Z\u4e00-\u9fa5]*\*{2,}")


def _load_rgb_array(fp: Path):
    """兼容 OpenCV 与 PIL 读取 RGB 图像数组，保证无 cv2 环境下也可运行。"""
    if cv2 is not None:
        bgr = cv2.imread(str(fp))
        if bgr is not None:
            return bgr[:, :, ::-1].copy()
    try:
        from PIL import Image
        return np.asarray(Image.open(fp).convert("RGB"))
    except Exception:
        return None


def _calc_ui_occlusion(elem_box: list, ui_zones: list, card_style: str = "right"):
    """按 100x100 网格精确计算元素框与抖音原生 UI 热区的重叠占比(%)及命中区域名。"""
    active = {"top_sys", "comment", "bottom_nav", "card_bar" if card_style == "bar" else "card_right"}
    x, y, w, h = elem_box
    x0, y0 = max(0, int(round(x))), max(0, int(round(y)))
    x1, y1 = min(100, int(round(x + w))), min(100, int(round(y + h)))
    if x1 <= x0 or y1 <= y0:
        return 0.0, []
    mask = np.zeros((100, 100), dtype=bool)
    hits = []
    for z in ui_zones:
        if z["id"] not in active:
            continue
        zx, zy, zw, zh = z["box"]
        ix1, iy1 = max(x, zx), max(y, zy)
        ix2, iy2 = min(x + w, zx + zw), min(y + h, zy + zh)
        if ix2 > ix1 and iy2 > iy1:
            r = (ix2 - ix1) * (iy2 - iy1) / max(1e-6, w * h) * 100.0
            if r >= 5.0:
                hits.append(z["name"])
                mask[max(0, int(round(zy))):min(100, int(round(zy + zh))),
                     max(0, int(round(zx))):min(100, int(round(zx + zw)))] = True
    occ = float(mask[y0:y1, x0:x1].sum()) / max(1, (x1 - x0) * (y1 - y0)) * 100.0
    return round(occ, 1), hits


def _run_frame_ocr_boxes(fp: Path, ocr_engine=None):
    """对单张关键帧运行本地 RapidOCR，返回归一化百分比坐标文字框列表 [{txt, box:[x,y,w,h], yc}]。"""
    rgb = _load_rgb_array(fp)
    if rgb is None:
        return [], None
    H, W = rgb.shape[:2]
    if ocr_engine is None:
        try:
            from rapidocr_onnxruntime import RapidOCR
            ocr_engine = RapidOCR()
        except Exception:
            return [], (H, W)
    try:
        res, _ = ocr_engine(rgb[:, :, ::-1])
    except Exception:
        return [], (H, W)
    out = []
    for item in (res or []):
        try:
            pts, txt = item[0], str(item[1]).strip()
            if not txt:
                continue
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            bx = max(0.0, min(xs) / W * 100.0)
            by = max(0.0, min(ys) / H * 100.0)
            bw = max(1.0, (max(xs) - min(xs)) / W * 100.0)
            bh = max(1.0, (max(ys) - min(ys)) / H * 100.0)
            out.append(dict(txt=txt, box=[round(bx, 1), round(by, 1), round(bw, 1), round(bh, 1)], yc=round(by + bh / 2.0, 1)))
        except Exception:
            continue
    return out, (H, W)


def compute_scene_elements_local(sid: str, meta: dict, keyframes: list, lt_item: dict = None, kb: dict = None, ocr_engine=None) -> dict:
    """
    100% 离线本地规则引擎：针对保健品/功能食品「半身桌播+实物展示」场景，
    严格读取 data/kb_rules.json 的 scene_elements_rules 阈值与 UI 热区，
    结合多帧前景 ROI 物理测光 + RapidOCR 五区文字定位 + 几何遮挡核算，输出与 scene_elements_kb.js 完全一致的单场结构。
    """
    kb = kb or load_kb_rules()
    se_cfg = kb.get("scene_elements_rules") or {}
    ui_zones = se_cfg.get("ui_zones") or DEFAULT_UI_ZONES
    th = se_cfg.get("thresholds") or {}
    occ_fail_th = float(th.get("ui_overlap_fail_pct", 35.0))
    occ_warn_th = float(th.get("ui_overlap_warn_pct", 15.0))
    over_fail_th = float(th.get("prod_overexp_fail_pct", 18.0))
    over_warn_th = float(th.get("prod_overexp_warn_pct", 8.0))
    diff_fail_th = float(th.get("prod_face_diff_fail", 42.0))
    diff_warn_th = float(th.get("prod_face_diff_warn", 25.0))

    kf_rel = [k["file"] for k in (keyframes or []) if (SITE_ROOT / k["file"]).exists()]
    good_rel = [f for f in kf_rel if "noface" not in f and "occluded" not in f]
    use_rel = good_rel[:4] if good_rel else kf_rel[:4]
    if not use_rel:
        return None

    disp_img = use_rel[0]
    alt_img = use_rel[2] if len(use_rel) > 2 else (use_rel[1] if len(use_rel) > 1 else disp_img)

    # 1) 多帧物理测算：前景桌台产品区 ROI [12, 52, 76, 20] 亮度/过曝 + 形态门禁特征（中景肤色面积 + 前景桌台纹理复杂度）
    prod_roi = [12, 52, 76, 20]
    prod_lums, prod_overs, fg_edges, mid_skin_ratios = [], [], [], []
    for rel in use_rel[:3]:
        rgb = _load_rgb_array(SITE_ROOT / rel)
        if rgb is None:
            continue
        H, W = rgb.shape[:2]
        # 前景桌台区 [12..88%, 52..72%]
        fg = rgb[int(H * 0.52):int(H * 0.72), int(W * 0.12):int(W * 0.88)].astype(np.float32)
        r, g, b = fg[:, :, 0], fg[:, :, 1], fg[:, :, 2]
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        cmax = np.maximum(np.maximum(r, g), b)
        cmin = np.minimum(np.minimum(r, g), b)
        sat = np.where(cmax > 1e-3, (cmax - cmin) / np.maximum(cmax, 1.0) * 255.0, 0.0)
        prod_lums.append(float(np.median(lum)))
        prod_overs.append(float(((lum >= 242.0) & (sat <= 32.0)).mean() * 100.0))
        gx = np.abs(np.diff(lum, axis=1)).mean()
        gy = np.abs(np.diff(lum, axis=0)).mean()
        fg_edges.append(float(gx + gy))

        # 中景主体肤色占比（Y:20..70%, X:15..85%），识别超大头怼脸/居家露肤非桌播形态
        mid = rgb[int(H * 0.20):int(H * 0.70), int(W * 0.15):int(W * 0.85)].astype(np.float32)
        mr, mg, mb = mid[:, :, 0], mid[:, :, 1], mid[:, :, 2]
        y_ch = 0.299 * mr + 0.587 * mg + 0.114 * mb
        cr_ch = (mr - y_ch) * 0.713 + 128.0
        cb_ch = (mb - y_ch) * 0.564 + 128.0
        skin_m = (cr_ch >= 133) & (cr_ch <= 173) & (cb_ch >= 77) & (cb_ch <= 127) & (y_ch >= 50)
        mid_skin_ratios.append(float(skin_m.mean()))

    prod_lum = round(float(np.median(prod_lums)), 1) if prod_lums else None
    prod_overexp = round(float(np.median(prod_overs)), 1) if prod_overs else None
    fg_edge = float(np.median(fg_edges)) if fg_edges else 12.0
    mid_skin = float(np.median(mid_skin_ratios)) if mid_skin_ratios else 0.15

    # 2) 本地 RapidOCR 屏幕五区要素扫描（主代表帧 + 对照帧）
    ocr_boxes, _ = _run_frame_ocr_boxes(SITE_ROOT / disp_img, ocr_engine=ocr_engine)
    alt_boxes, _ = (_run_frame_ocr_boxes(SITE_ROOT / alt_img, ocr_engine=ocr_engine) if alt_img != disp_img else ([], None))
    ocr_avail = len(ocr_boxes) > 0 or len(alt_boxes) > 0

    z1_boxes = [b for b in ocr_boxes if 10.5 <= b["yc"] <= 26.5]
    z2_boxes = [b for b in ocr_boxes if 26.5 < b["yc"] <= 56.0 and (b["box"][0] < 24.0 or (b["box"][0] + b["box"][2]) > 76.0)]
    z3_all = [b for b in (ocr_boxes + alt_boxes) if 26.0 <= b["yc"] <= 62.0 and 20.0 <= b["box"][0] <= 72.0]
    z5_boxes = [b for b in ocr_boxes if 71.5 <= b["yc"] <= 93.0]

    # 检测底部卡片样式（横条 vs 右下小卡）
    has_bar_card = any(b["box"][0] > 60 and b["yc"] >= 82 and ("领券抢购" in b["txt"] or "去抢购" in b["txt"]) for b in z5_boxes)
    card_style = "bar" if has_bar_card else "right"

    # 3) 前置形态门禁：若中景肤色过大 (>0.40) 且前景桌面纹理极低 (<8.5) 且顶部/侧边几乎零常驻贴片 -> 判为非半身桌播
    top_side_cnt = len(z1_boxes) + len(z2_boxes)
    if mid_skin >= 0.38 and fg_edge < 8.8 and top_side_cnt <= 2:
        exclude_reason = (
            f"【本地形态门禁拦截 · 疑似非半身桌播实物展示】检测到中景皮肤占比偏高({mid_skin*100:.0f}%)、"
            f"前景桌台区纹理密度低({fg_edge:.1f})且顶部/侧边常规信息贴片稀少({top_side_cnt}块)，"
            "疑似居家无桌站播或超近景达人怼脸播，按边界原则暂不硬套品牌半身桌播评分。"
        )
        return {
            "sid": sid, "name": meta.get("name", ""), "product": meta.get("product", ""),
            "crowd": meta.get("crowd", ""), "tier_label": meta.get("tier_label", ""),
            "median_online": meta.get("median_online"), "orders_pm": meta.get("orders_pm"),
            "gap_rate_pct": meta.get("gap_rate_pct"),
            "adapted": False, "boundary_tag": "excluded_auto", "exclude_reason": exclude_reason,
            "quick_obs": "由本地规则自动拦截；若该场确属半身桌播实物展示，可在复盘确认后切换为常规模式。",
            "display_img": disp_img, "alt_img": alt_img, "card_style": card_style, "prod_roi": None,
            "tier": "形态不符（本地门禁拦截）", "tier_cls": "b", "summary_one": exclude_reason,
            "benchmark_sid": "28", "benchmark_name": "OXYENERGY 氧气能量（T3六维全绿总标杆）",
            "rules": {f"R{i}": "na" for i in range(1, 7)}, "pass_cnt": 0, "mid_cnt": 0, "fail_cnt": 0,
            "flags": dict(has_handcard=False, has_ref_prop=False, top_hook_ok=False, junk_present=False, ui_occluded=False),
            "metrics": dict(face_lum=(lt_item or {}).get("pixel_metrics", {}).get("face_lum"),
                            bg_lum=(lt_item or {}).get("pixel_metrics", {}).get("bg_lum"),
                            bg_sat=(lt_item or {}).get("pixel_metrics", {}).get("bg_sat"),
                            prod_lum=None, prod_overexp_pct=None, prod_face_diff=None,
                            max_ui_overlap_pct=0.0, occ_fail_cnt=0,
                            light_bal_status="na", light_bal_label="非桌播不适用"),
            "host_note": "本地形态门禁识别为非标准半身桌播实物展示。",
            "light_balance_note": "非桌面实物展示构图，不测前景产品光比。",
            "elements": [dict(cat="E1-3", zone="形态拦截", label="疑似无桌/超近景构图（本地门禁触发）",
                              box=[15, 20, 70, 52], status="warn", check_ui=False, occluded_pct=0.0, hit_ui_zones=[],
                              note=exclude_reason)],
            "top3_actions": [
                "本场已触发本地前置形态门禁（非半身桌播实物展示），不硬套品牌桌播评分体系。",
                "若属强个人 IP 达人实证播法，重点关注话术 12 锚点与情绪稳态即可。",
                "如后续切换为常规桌面实物讲品，重新入库将自动启用 R1–R6 完整规则检查。"
            ],
            "source_mode": "local_rule_engine",
        }

    # 4) 常规适配场次：逐条按本地规则判定 R1 ~ R6 + 构建可视化要素框
    pm = (lt_item or {}).get("pixel_metrics") or {}
    face_lum = pm.get("face_lum")
    bg_lum = pm.get("bg_lum")
    bg_sat = pm.get("bg_sat")
    clean_area_pct = (lt_item or {}).get("clean_area_pct", 32.0)
    prod_face_diff = round(prod_lum - face_lum, 1) if (prod_lum is not None and face_lum is not None) else None

    elements = []
    actions = []

    # --- R1: 顶部黄金区信息有效率 ---
    top_txt = " ".join(b["txt"] for b in z1_boxes)
    top_has_hard = bool(SE_TOP_HARD_RE.search(top_txt))
    top_only_fluff = bool(SE_TOP_FLUFF_RE.search(top_txt)) and not top_has_hard
    if ocr_avail:
        if top_has_hard:
            r1 = "pass"
            elements.append(dict(cat="E3-1", zone="顶部区", label=f"顶部硬利益/参数：{top_txt[:22]}",
                                 box=[4, 11, 92, 15], status="good", check_ui=False, occluded_pct=0.0, hit_ui_zones=[],
                                 note=f"本地 OCR 识别到有效硬信息（{top_txt[:36]}），首屏钩子明确。"))
        elif top_only_fluff or not z1_boxes:
            r1 = "fail"
            lbl = f"顶部空口号/活动词：{top_txt[:20]}" if top_txt else "顶部黄金区缺少利益点贴片"
            elements.append(dict(cat="E3-1", zone="顶部区", label=lbl,
                                 box=[4, 11, 92, 15], status="bad", check_ui=False, occluded_pct=0.0, hit_ui_zones=[],
                                 note="顶部 Y:11–26% 未检出直接价格/规格/人群分流硬钩子，浪费新客前 3 秒黄金注意力。"))
            actions.append("替换顶部空口号或纯活动标题，直接写「核心硬参数/含量 + 单日到手价 + 适用人群分流」强钩子。")
        else:
            r1 = "mid"
            elements.append(dict(cat="E3-1", zone="顶部区", label=f"顶部常规标题：{top_txt[:22]}",
                                 box=[4, 11, 92, 15], status="warn", check_ui=False, occluded_pct=0.0, hit_ui_zones=[],
                                 note=f"已识别顶部文案（{top_txt[:34]}），建议进一步突出量化参数或直接立减金额。"))
    else:
        r1 = "mid"
        elements.append(dict(cat="E3-1", zone="顶部区", label="顶部黄金钩子区（离线未启用OCR）",
                             box=[4, 11, 92, 15], status="warn", check_ui=False, occluded_pct=0.0, hit_ui_zones=[],
                             note="当前环境未安装 RapidOCR，请人工核验顶部是否写了硬利益点而非品牌空口号。"))

    # --- 侧边信息卡 E3-2 ---
    side_txt = " ".join(b["txt"] for b in z2_boxes)
    has_side_card = bool(SE_SIDE_INFO_RE.search(side_txt))
    if has_side_card:
        sb = z2_boxes[0]["box"]
        sbox = [2 if sb[0] < 50 else 74, 30, 24, 24]
        occ_s, hits_s = _calc_ui_occlusion(sbox, ui_zones, card_style)
        elements.append(dict(cat="E3-2", zone="侧边安全区", label=f"侧边人群/吃法常驻卡：{side_txt[:18]}",
                             box=sbox, status="good", check_ui=True, occluded_pct=occ_s, hit_ui_zones=hits_s,
                             note=f"在侧边安全区检出人群/吃法/成分信息（{side_txt[:32]}），避开底部遮挡。"))

    # --- R5: 卖点具象化（手卡/大牌子检测 + 桌台实物纹理） ---
    hc_hits = [b for b in z3_all if SE_HANDCARD_RE.search(b["txt"])]
    has_handcard = len(hc_hits) > 0
    if not ocr_avail:
        r5 = "mid"
    elif has_handcard:
        r5 = "pass"
        hb = hc_hits[0]["box"]
        hbox = [max(10, hb[0] - 4), max(26, hb[1] - 4), min(46, max(28, hb[2] + 12)), min(26, max(16, hb[3] + 12))]
        occ_h, hits_h = _calc_ui_occlusion(hbox, ui_zones, card_style)
        elements.append(dict(cat="E3-3", zone="中景手卡", label=f"检出硬证据/对比手卡：{hc_hits[0]['txt'][:16]}",
                             box=hbox, status="good", check_ui=True, occluded_pct=occ_h, hit_ui_zones=hits_h,
                             note="本地 OCR 在中景手卡区捕获量化/检测/比价文字，卖点视觉具象化达标。"))
    elif has_side_card and fg_edge >= 13.0:
        r5 = "mid"
        actions.append("补齐 1–2 块 A3 大字对比手卡（如量化换算「顶几个鸡蛋/几瓶牛奶」或检测报告），避免只靠静态贴片与口播。")
    else:
        r5 = "fail"
        actions.append("当前画面未检出大字对比/检测手卡，建议开播配齐量化换算卡与桌面参照物（摇摇杯/赠品杯/实物）。")

    # --- 前景桌台实物区 E2-1 & 人-货打光平衡 ---
    if prod_face_diff is not None and abs(prod_face_diff) >= diff_fail_th:
        lb_status, lb_label = "bad", f"人-货明暗割裂（差值 {prod_face_diff:+.1f}）"
    elif (prod_face_diff is not None and abs(prod_face_diff) >= diff_warn_th) or (prod_overexp is not None and prod_overexp >= over_warn_th):
        lb_status, lb_label = "mid", "轻度明暗差 / 亮包装反光留意"
    else:
        lb_status, lb_label = "good", "人-货打光均衡"

    fg_occ, fg_hits = _calc_ui_occlusion(prod_roi, ui_zones, card_style)
    fg_st = "warn" if lb_status == "bad" else "good"
    elements.append(dict(
        cat="E2-1", zone="前景桌台",
        label=f"前景桌面实物区（亮 {prod_lum} · 高光 {prod_overexp}%）",
        box=prod_roi, status=fg_st, check_ui=True, occluded_pct=fg_occ, hit_ui_zones=fg_hits,
        note=f"人-货亮度差 {prod_face_diff:+.1f}（货亮 {prod_lum} vs 肤亮 {face_lum}），" +
             ("存在较明显人-货曝光差，建议微调面光仰角或倾斜反光包装。" if lb_status == "bad" else "前景产品陈列与主体受光基本协调。")
             if prod_face_diff is not None else "前景桌面实物区域定位完成。"
    ))

    # --- R4: 底部平台 UI 遮挡检测（核心硬约束） ---
    bot_core_hits = [b for b in z5_boxes if SE_BOT_CORE_RE.search(b["txt"]) and not SE_SYS_CHAT_RE.search(b["txt"])]
    max_occ, occ_fail_cnt = 0.0, 0
    if bot_core_hits:
        xs0 = min(b["box"][0] for b in bot_core_hits)
        ys0 = min(b["box"][1] for b in bot_core_hits)
        xs1 = max(b["box"][0] + b["box"][2] for b in bot_core_hits)
        ys1 = max(b["box"][1] + b["box"][3] for b in bot_core_hits)
        bbox = [round(max(2.0, xs0 - 2), 1), round(max(72.0, ys0 - 1), 1),
                round(min(96.0, max(28.0, xs1 - xs0 + 4)), 1), round(min(21.0, max(10.0, ys1 - ys0 + 3)), 1)]
        occ_b, hits_b = _calc_ui_occlusion(bbox, ui_zones, card_style)
        max_occ = occ_b
        if occ_b >= occ_fail_th:
            occ_fail_cnt = 1
        bot_sample = " / ".join(dict.fromkeys(b["txt"][:12] for b in bot_core_hits[:3]))
        elements.append(dict(
            cat="E3-4", zone="底部禁区", label=f"底部核心背书落入 UI 死区：{bot_sample[:24]}",
            box=bbox, status="bad" if occ_b >= occ_fail_th else "warn",
            check_ui=True, occluded_pct=occ_b, hit_ui_zones=hits_b,
            note=f"在 Y>72% 区域检出核心背书文案（{bot_sample}），与抖音原生 UI 重叠 {occ_b}%！"
        ))
        r4 = "fail" if occ_b >= occ_fail_th else "mid"
        actions.insert(0, f"立刻将底部 Y>72% 被公屏/弹窗遮挡的核心背书（「{bot_sample[:22]}」，遮挡 {occ_b}%）上移至安全区或做成手卡！")
    else:
        r4 = "mid" if (prod_overexp is not None and prod_overexp >= over_fail_th) else "pass"

    # --- R2 / R3 / R6: 基于光学+版式密度本地规则 ---
    if (bg_sat is not None and bg_sat >= 42.0) or clean_area_pct < 18.0 or len(ocr_boxes) >= 42:
        r3 = "fail"
        ocr_bit = f"、全屏文字块 {len(ocr_boxes)} 处" if ocr_avail else ""
        actions.append(f"给画面贴片瘦身并撤除高饱和背景（背饱 {bg_sat}、纯净区 {clean_area_pct}%{ocr_bit}），控在顶条+左卡+实物 3 块以内。")
    elif (bg_sat is not None and bg_sat > 26.0) or len(ocr_boxes) >= 30:
        r3 = "mid"
    else:
        r3 = "pass"

    if bg_lum is not None and bg_lum < 120.0:
        r2 = "fail"
        actions.append(f"背景偏暗/易混入杂乱展馆干扰（背亮 {bg_lum} < 120），换用浅米白/浅灰白干净背景板并做边缘清桌检查。")
    elif (bg_sat is not None and bg_sat >= 42.0) or (bg_lum is not None and bg_lum < 155.0):
        r2 = "mid"
    else:
        r2 = "pass"

    if r2 == "pass" and r3 == "pass" and (face_lum is None or face_lum >= 165.0):
        r6 = "pass"
    elif r2 == "fail" or r3 == "fail":
        r6 = "fail"
    else:
        r6 = "mid"

    rules = dict(R1=r1, R2=r2, R3=r3, R4=r4, R5=r5, R6=r6)
    pass_cnt = sum(1 for v in rules.values() if v == "pass")
    mid_cnt = sum(1 for v in rules.values() if v == "mid")
    fail_cnt = sum(1 for v in rules.values() if v == "fail")

    rule_short = {"R1": "信息有效率", "R2": "主题关联/背景净度", "R3": "视觉密度适度",
                  "R4": "UI零遮挡与可见性", "R5": "卖点具象化", "R6": "人群档次匹配"}
    fail_names = [rule_short[k] for k, v in rules.items() if v == "fail"]
    if fail_cnt == 0 and pass_cnt >= 5:
        tier, tier_cls = "半身桌播标杆档", "g"
        summary_one = f"本地规则体检 {pass_cnt} 绿 / 0 红，顶部信息、安全区避让与前景陈列均达标，可直接作为同体量标杆。"
    elif fail_cnt <= 1 and pass_cnt >= 3:
        tier, tier_cls = "局部硬伤可快修", "y"
        summary_one = f"本地规则体检 {pass_cnt}绿/{mid_cnt}黄/{fail_cnt}红，优先修复【{'、'.join(fail_names) if fail_names else '细节微调'}】即可快速提档。"
    else:
        tier, tier_cls = "多项硬伤优先改造", "r"
        summary_one = f"本地规则检出 {fail_cnt} 项硬伤【{'、'.join(fail_names)}】，优先调整顶底贴片与背景洁净度（0 硬件成本当天生效）。"

    med_on = meta.get("median_online")
    if med_on is not None and med_on >= 1000:
        bm_sid, bm_name = "31", "刘媛媛·1121钙尔奇（T4白棚标杆，配28底部避让）"
    elif med_on is not None and med_on >= 300:
        bm_sid, bm_name = "28", "OXYENERGY 氧气能量（T3六维全绿总标杆）"
    elif med_on is not None and med_on >= 100:
        bm_sid, bm_name = "23", "诺特兰德·1114主播2（T2手卡标杆，配28顶/底版式）"
    else:
        bm_sid, bm_name = "27", "CPTKING 赛霸·1115（T1硬参数零空窗标杆）"

    if not ocr_avail:
        actions.append("当前环境未启用 RapidOCR，顶部钩子、手卡与底部文字遮挡已暂标黄灯；安装 requirements.txt 后可全自动检出。")
    while len(actions) < 3:
        if len(actions) == 0:
            actions.append("核心场景布局与 UI 防遮挡已达标，保持浅净背景、安全区贴片与清晰桌摆节奏即可。")
        elif len(actions) == 1:
            actions.append("开播前 1 分钟固定做「边缘穿帮清桌检查」（移走纸巾/私物/空架）并核对主播穿搭与品类一致性。")
        else:
            actions.append("对比同体量标杆（如 28 氧气能量 / 27 赛霸），持续强化手举对比手卡与桌面参照物配合。")

    host_note = (
        f"本地规则自动巡检（OCR 识别文字框 {len(ocr_boxes)} 处、手卡={'检出' if has_handcard else '未检出'}）；"
        "主播穿搭细节与穿帮杂物建议结合下方人工复核位做 10 秒终审。"
    ) if ocr_avail else (
        "本地物理像素规则已完成形态门禁、背景净度与人-货光比巡检（当前环境未启用 RapidOCR，文字类要素建议安装 requirements.txt 后自动识别或人工复核）。"
    )

    return {
        "sid": sid, "name": meta.get("name", ""), "product": meta.get("product", ""),
        "crowd": meta.get("crowd", ""), "tier_label": meta.get("tier_label", ""),
        "median_online": med_on, "orders_pm": meta.get("orders_pm"), "gap_rate_pct": meta.get("gap_rate_pct"),
        "adapted": True,
        "boundary_tag": "ip_repurchase" if "东方甄选" in str(meta.get("name", "")) else "normal",
        "exclude_reason": "", "quick_obs": "",
        "display_img": disp_img, "alt_img": alt_img, "card_style": card_style, "prod_roi": prod_roi,
        "tier": tier, "tier_cls": tier_cls, "summary_one": summary_one,
        "benchmark_sid": bm_sid, "benchmark_name": bm_name,
        "rules": rules, "pass_cnt": pass_cnt, "mid_cnt": mid_cnt, "fail_cnt": fail_cnt,
        "flags": dict(
            has_handcard=has_handcard, has_ref_prop=bool(fg_edge >= 15.0),
            top_hook_ok=bool(r1 == "pass"), junk_present=bool(r2 == "fail"),
            ui_occluded=bool(max_occ >= occ_fail_th),
        ),
        "metrics": dict(
            face_lum=face_lum, bg_lum=bg_lum, bg_sat=bg_sat,
            prod_lum=prod_lum, prod_overexp_pct=prod_overexp, prod_face_diff=prod_face_diff,
            max_ui_overlap_pct=max_occ, occ_fail_cnt=occ_fail_cnt,
            light_bal_status=lb_status, light_bal_label=lb_label,
        ),
        "host_note": host_note,
        "light_balance_note": f"多帧实测前景产品亮 {prod_lum} vs 纯肤亮 {face_lum}（差值 {prod_face_diff:+.1f}），前景高亮≥242 占 {prod_overexp}%；背景亮 {bg_lum} / 饱和 {bg_sat}。" if prod_face_diff is not None else "已完成前景 ROI 基础测光。",
        "elements": elements,
        "top3_actions": actions[:3],
        "source_mode": "local_rule_engine",
    }


def merge_scene_elements_kb(sid: str, se_item: dict):
    """将单场场景要素本地规则分析结果合入 data/scene_elements_kb.js，并自动刷新顶部 4 项 KPI。"""
    se_path = SITE_ROOT / "data" / "scene_elements_kb.js"
    if not se_path.exists() or not se_item:
        return
    se_kb = load_js_var(se_path)
    se_kb.setdefault("sessions", {})[sid] = se_item
    all_s = list(se_kb["sessions"].values())
    ad_s = [s for s in all_s if s.get("adapted")]
    n_tot, n_ad, n_ex = len(all_s), len(ad_s), len(all_s) - len(ad_s)
    n_ip = sum(1 for s in ad_s if s.get("boundary_tag") == "ip_repurchase")
    n_ui = sum(1 for s in ad_s if (s.get("rules") or {}).get("R4") == "fail")
    n_top = sum(1 for s in ad_s if not (s.get("flags") or {}).get("top_hook_ok"))
    n_g = sum(1 for s in ad_s if s.get("tier_cls") == "g")
    n_y = sum(1 for s in ad_s if s.get("tier_cls") == "y")
    n_r = sum(1 for s in ad_s if s.get("tier_cls") == "r")
    se_kb["updated_at"] = datetime.date.today().isoformat()
    se_kb["kpis"] = [
        {"val": f"{n_ad} / {n_tot} 场", "label": f"适配半身桌播实物展示（拦截 {n_ex} 场非桌播形态）", "color": "#2e8b7a"},
        {"val": f"{n_ui} / {n_ad} 场", "label": "存在底部核心背书/卖点被抖音公屏或弹窗遮挡 (R4硬伤)", "color": "#b5624a"},
        {"val": f"{n_top} / {n_ad} 场", "label": "顶部黄金区放纯品牌名/活动词/空洞口号 (R1待改)", "color": "#a8792a"},
        {"val": f"{n_g}绿 · {n_y}黄 · {n_r}红", "label": f"{n_ad}场专项分级（含 {n_ip} 场东方甄选复购IP单列边界）", "color": "#4c6b8a"},
    ]
    se_path.write_text(
        "window.__SCENE_EL_KB = " + json.dumps(se_kb, ensure_ascii=False, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )


# ==============================================================================
# 7. 跨平台压缩网页秒开版 MP4（540p + yuv420p + faststart）
# ==============================================================================
def compress_web_video(video_path: Path, ffmpeg: str) -> Path:
    dst = OUT_VIDEO_DIR / video_path.name
    if dst.exists() and dst.stat().st_size > 500_000:
        print(f"  [视频压缩] 已存在跳过: {dst.name}")
        return dst
    t0 = time.time()
    print("  [视频压缩] 正在压制 540p 网页秒开版（拖时间轴不卡顿、体积缩小 ~20 倍）...")
    vf = "scale='if(gte(iw,ih),-2,min(540,iw))':'if(gte(iw,ih),min(540,ih),-2)',format=yuv420p"
    tmp = dst.with_suffix(".tmp.mp4")
    # Mac 优先硬件加速，Windows/Linux 自动用 libx264 veryfast
    enc_args = (
        ["-c:v", "h264_videotoolbox", "-b:v", "650k", "-maxrate", "900k", "-bufsize", "1800k"]
        if sys.platform == "darwin"
        else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-maxrate", "900k", "-bufsize", "1800k"]
    )
    res = subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(video_path), "-vf", vf, "-r", "24", *enc_args,
         "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "44100", "-movflags", "+faststart", str(tmp)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if res.returncode != 0 and sys.platform == "darwin":
        subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-i", str(video_path), "-vf", vf, "-r", "24",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-maxrate", "900k", "-bufsize", "1800k",
             "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-ar", "44100", "-movflags", "+faststart", str(tmp)],
            check=True,
        )
    os.replace(tmp, dst)
    print(f"  [视频压缩] 完成 ({time.time() - t0:.1f}s): {video_path.stat().st_size/1024/1024:.0f}MB -> {dst.stat().st_size/1024/1024:.1f}MB")
    return dst


# ==============================================================================
# 8. 单场完整组装与合入网站（自动分配新编号、更新 overview / lighting_kb / index）
# ==============================================================================
def analyze_one_video(video_path: Path, name: str, product: str, price: str, crowd: str, skip_compress: bool = False):
    ffmpeg = get_ffmpeg()
    ov_path = SITE_ROOT / "data" / "overview.js"
    lt_path = SITE_ROOT / "data" / "lighting_kb.js"
    ov = load_js_var(ov_path)
    lt = load_js_var(lt_path)

    # 分配新场次编号（若同 basename 已存在则覆盖更新，否则顺延 +1）
    existing = next((s for s in ov["sessions"] if s.get("basename") == video_path.name), None)
    if existing:
        sid = existing["id"]
    else:
        max_id = max((int(s["id"]) for s in ov["sessions"] if str(s["id"]).isdigit()), default=0)
        sid = f"{max_id + 1:02d}"

    print(f"\n================ 开始分析 场次 {sid} · {name} ================")
    cache_prefix = WORK_DIR / f"s{sid}_{re.sub(r'[^0-9A-Za-z_-]+', '_', video_path.stem)[:32]}"
    asr_data = run_asr(video_path, Path(f"{cache_prefix}_asr.json"), ffmpeg)
    ocr_data = run_ocr(video_path, Path(f"{cache_prefix}_ocr.json"), ffmpeg)
    av_data = run_av_extract(video_path, sid, ffmpeg, asr_data, ocr_data)

    n_sec = av_data["n_sec"]
    dur_min = max(1.0, n_sec / 60.0)
    utts_raw = asr_data["utts"]

    # 逐句标签 + 12 锚点命中
    sec_func = [3] * n_sec
    sec_txt = [""] * n_sec
    sec_cps = [None] * n_sec
    unified_utts, anchor_hits = [], []
    anchor_ev = {aid: [] for aid in ANCHOR_PATTERNS}
    total_chars, addr_cnt_all, part_cnt_all, urge_cnt_all, q_cnt = 0, 0, 0, 0, 0

    for u in utts_raw:
        t0, t1, tx = u["t0"], u["t1"], u["txt"]
        fi = map_text_to_func(tx)
        r_no = 1 if t0 < n_sec / 3 else (2 if t0 < 2 * n_sec / 3 else 3)
        cps = round(len(tx) / max(0.3, t1 - t0), 2)
        total_chars += len(tx)
        addr_cnt_all += sum(tx.count(w) for w in ADDR_WORDS)
        part_cnt_all += sum(tx.count(w) for w in PARTICLE_WORDS)
        urge_cnt_all += sum(tx.count(w) for w in URGE_WORDS)
        if "?" in tx or "？" in tx or "吗" in tx:
            q_cnt += 1

        s_mid = min(n_sec - 1, max(0, int((t0 + t1) / 2)))
        for s_i in range(max(0, int(t0)), min(n_sec, int(math.ceil(t1)))):
            sec_func[s_i] = fi
            sec_cps[s_i] = cps
            if not sec_txt[s_i]:
                sec_txt[s_i] = tx[:80]

        unified_utts.append(dict(
            t0=t0, t1=t1, r=r_no, fn=FUNC_LIST[fi][0],
            vh=av_data["vh_sec"][s_mid], cps=cps, tx=tx, ai=0,
            f0=av_data["f0_sec"][s_mid], sm=av_data["smile_sec"][s_mid], tg=[],
        ))
        for aid, (bid, _aname, ashort, pat) in ANCHOR_PATTERNS.items():
            if re.search(pat, tx):
                anchor_hits.append([int(round(t0)), int(bid[1]) - 1, aid, ashort, tx[:60]])
                if len(anchor_ev[aid]) < 3:
                    anchor_ev[aid].append(dict(t=int(round(t0)), txt=tx[:60]))

    # func_spans & func_stats
    func_spans = []
    cf, ct0 = sec_func[0], 0
    for i in range(1, n_sec):
        if sec_func[i] != cf:
            func_spans.append([ct0, i - 1, cf])
            cf, ct0 = sec_func[i], i
    func_spans.append([ct0, n_sec - 1, cf])

    func_stats = []
    for fi, (fn_nm, fn_col) in enumerate(FUNC_LIST):
        idxs = [i for i in range(n_sec) if sec_func[i] == fi]
        vhs = [av_data["vh_sec"][i] for i in idxs]
        cpss = [sec_cps[i] for i in idxs if sec_cps[i] is not None]
        func_stats.append(dict(
            func=fn_nm, color=fn_col, secs=len(idxs), pct=round(len(idxs) / max(1, n_sec) * 100.0, 1),
            vh=round(sum(vhs) / len(vhs), 1) if vhs else None,
            cps=round(sum(cpss) / len(cpss), 2) if cpss else None,
        ))

    # 12 锚点 boards（严格由 data/kb_rules.json 驱动，修改知识库即生效）
    kb = load_kb_rules()
    boards, v5_score = score_anchors_from_kb(kb, unified_utts, dur_min)

    # 逐分钟统计、空窗与高峰
    n_mins = math.ceil(n_sec / 60.0)
    ord_sec = ocr_data.get("orders_sec") or [0] * n_sec
    on_arr = ocr_data.get("online") or [None] * n_sec

    minute_stats = []
    for mi in range(n_mins):
        t0, t1 = mi * 60, min(n_sec - 1, (mi + 1) * 60 - 1)
        dur = t1 - t0 + 1
        valid = dur >= 25
        ords = int(sum(ord_sec[t0 : min(len(ord_sec), t1 + 1)])) if ocr_data.get("orders_total", 0) > 0 else None
        ons = [on_arr[s] for s in range(t0, min(len(on_arr), t1 + 1)) if on_arr[s] is not None]
        on_avg = round(float(np.mean(ons)), 1) if ons else None
        net_d = int(ons[-1] - ons[0]) if len(ons) >= 2 else None
        inf = max(0, net_d) if net_d is not None else None
        dom_fi = max(range(4), key=lambda k: sec_func[t0 : t1 + 1].count(k))
        vhs = av_data["vh_sec"][t0 : t1 + 1]
        sms = [av_data["smile_sec"][s] for s in range(t0, t1 + 1) if av_data["smile_sec"][s] is not None]
        cpss = [sec_cps[s] for s in range(t0, t1 + 1) if sec_cps[s] is not None]
        snip = " ".join(u["tx"] for u in unified_utts if t0 <= u["t0"] <= t1)[:110]
        minute_stats.append(dict(
            m=mi, t0=t0, t1=t1, span=f"{fmt_t(t0)}–{fmt_t(t1 + 1)}", dur=dur, valid=valid,
            orders=ords, is_gap=bool(valid and ords == 0), is_peak=False,
            online_avg=on_avg, net_delta=net_d, inflow=inf, func=FUNC_LIST[dom_fi][0],
            price_pct=round(sec_func[t0 : t1 + 1].count(2) / max(1, dur) * 100.0, 1),
            vh=round(float(np.mean(vhs)), 1) if vhs else None,
            cps=round(float(np.mean(cpss)), 2) if cpss else None,
            addr_cnt=sum(snip.count(w) for w in ADDR_WORDS), snip=snip,
            face_rate=round(float(np.mean(av_data["face_sec"][t0 : t1 + 1])), 3),
            smile=round(float(np.mean(sms)), 3) if sms else None,
            motion=round(float(np.mean(av_data["motion_sec"][t0 : t1 + 1])), 1),
            ai_ratio=0.0, urge_cnt=sum(snip.count(w) for w in URGE_WORDS), outflow=min(0, net_d) if net_d is not None else None,
        ))

    valid_ms = [m for m in minute_stats if m["valid"] and m["orders"] is not None]
    avg_ord = float(np.mean([m["orders"] for m in valid_ms])) if valid_ms else 0.0
    peak_ms = sorted([m for m in valid_ms if m["orders"] > max(2, avg_ord * 1.25)], key=lambda x: x["orders"], reverse=True)[:2]
    for pm in peak_ms:
        pm["is_peak"] = True

    mean_vh = float(np.mean(av_data["vh_sec"]))
    valid_cpss = [c for c in sec_cps if c is not None]
    mean_cps = round(float(np.mean(valid_cpss)), 2) if valid_cpss else 5.2

    peaks = []
    for rk, pm in enumerate(peak_ms, 1):
        pre_t0, win_t1 = max(0, pm["t0"] - 150), min(n_sec - 1, pm["t1"] + 30)
        pre_h = [h for h in anchor_hits if pre_t0 <= h[0] < pm["t0"]]
        bur_h = [h for h in anchor_hits if pm["t0"] <= h[0] <= win_t1]
        peaks.append(dict(
            rank=rk, m=pm["m"], t0=pm["t0"], t1=pm["t1"], span=pm["span"], pre_t0=pre_t0, win_t1=win_t1,
            orders=pm["orders"], ord_vs_avg=round(pm["orders"] / max(0.5, avg_ord), 1),
            inflow=pm["inflow"], online_avg=pm["online_avg"], vh=pm["vh"],
            vh_diff=round(pm["vh"] - mean_vh, 1) if pm["vh"] is not None else None,
            cps=pm["cps"], cps_diff=round(pm["cps"] - mean_cps, 2) if pm["cps"] is not None else None,
            func=pm["func"],
            pre_anchors=list(dict.fromkeys(h[3] for h in pre_h))[:4],
            burst_anchors=list(dict.fromkeys(h[3] for h in bur_h))[:4],
            pre_quotes=[dict(t=h[0], tag=h[3], txt=h[4]) for h in pre_h[:4]],
            burst_quotes=[dict(t=h[0], tag=h[3], txt=h[4]) for h in bur_h[:4]],
        ))

    gap_ms = [m for m in valid_ms if m["is_gap"]]
    infs = [m["inflow"] for m in valid_ms if m["inflow"] is not None]
    inflow_avg = round(float(np.mean(infs)), 1) if infs else None
    gaps_out, high_flow_gap_cnt = [], 0
    for gm in gap_ms:
        if gm["inflow"] is not None and inflow_avg and gm["inflow"] >= inflow_avg * 0.75:
            cat, lvl = "有流量没接住", "high"
            high_flow_gap_cnt += 1
            cause = f"该时段进场 {gm['inflow']} 人/分但成交 0 单，说明正在讲的内容或报价未能打消新进观众犹豫。"
            fix = "先用 1 句话点明适用人群和日常困扰，再报出日常价对比、单日花费和明确链接号收口。"
        else:
            cat, lvl = "话术/状态偏弱", "warn"
            cause = "该分钟缺少明确的报价对比或下单引导，声音与互动节奏偏平。"
            fix = "每 90 秒做一次清晰到手清单与限时收口，拉开讲品与促单语调落差。"
        gaps_out.append(dict(
            t0=gm["t0"], t1=gm["t1"], span=gm["span"], dur_mins=1, inflow=gm["inflow"],
            online_avg=gm["online_avg"], vh=gm["vh"], cps=gm["cps"], price_pct=gm["price_pct"],
            func=gm["func"], category=cat, level=lvl, cause=cause, fix=fix, snip=gm["snip"][:100],
            face_rate=gm["face_rate"], emo_reasons=[], smile_avg=gm["smile"], addr_pm=gm["addr_cnt"],
        ))

    gap_rate = round(len(gap_ms) / len(valid_ms) * 100.0, 1) if valid_ms else None
    gap_analysis = enrich_gap_analysis(dict(
        valid_mins=len(valid_ms), gap_mins=len(gap_ms), gap_rate_pct=gap_rate,
        max_gap_mins=1 if gap_ms else 0, inflow_pm_avg=inflow_avg,
        active_stats=None, gap_stats=None, gaps=gaps_out, emo_gap_stats=None, emo_active_stats=None,
    ), mean_vh=mean_vh, mean_cps=mean_cps)

    # 三轮状态 + 宏观走势
    r_scores, rounds_out = [], []
    for ri in range(3):
        rt0, rt1 = int(n_sec * ri / 3), int(n_sec * (ri + 1) / 3) - 1
        r_face = round(float(np.mean(av_data["face_sec"][rt0 : rt1 + 1])) * 100)
        r_sms = [av_data["smile_sec"][s] for s in range(rt0, rt1 + 1) if av_data["smile_sec"][s] is not None]
        r_sm = round(float(np.mean(r_sms)), 3) if r_sms else 0.05
        r_vh = round(float(np.mean(av_data["vh_sec"][rt0 : rt1 + 1])), 1)
        r_ord = int(sum(ord_sec[rt0 : min(len(ord_sec), rt1 + 1)])) if ocr_data.get("orders_total", 0) > 0 else None
        sc = int(round(min(92, max(45, 48 + r_face * 0.2 + r_sm * 60 + (r_vh - 45) * 0.8))))
        r_scores.append(dict(round=ri + 1, span=f"{fmt_t(rt0)}–{fmt_t(rt1)}", score=sc, face_pct=r_face, smile=r_sm, vh=r_vh, orders=r_ord))
        rounds_out.append(dict(round=ri + 1, t0=rt0, t1=rt1, dur_live=rt1 - rt0 + 1, face_rate=r_face / 100.0, smile=r_sm, voice_high=r_vh))

    r3_vs_r1 = round(r_scores[2]["vh"] - r_scores[0]["vh"], 1)
    trend_tag = "渐入佳境 / 后程升温" if r3_vs_r1 >= 1.5 else ("随时间下滑 / 后程掉档" if r3_vs_r1 <= -2.0 else "全程高位稳态")
    trend_color = "#567a38" if r3_vs_r1 >= -1.5 else "#b5624a"

    # 统一 series
    ord_by_m = {m["m"]: m["orders"] for m in minute_stats}
    unified_series = []
    for i in range(n_sec):
        r_no = 1 if i < n_sec / 3 else (2 if i < 2 * n_sec / 3 else 3)
        fi = sec_func[i]
        unified_series.append([
            i, on_arr[i] if i < len(on_arr) else None, ord_by_m.get(i // 60),
            av_data["vh_sec"][i], sec_cps[i], fi, av_data["smile_sec"][i], av_data["expr_sec"][i],
            av_data["f0_sec"][i], av_data["face_sec"][i], 0, r_no, FUNC_LIST[fi][0], sec_txt[i],
        ])

    # 汇总 meta
    med_on = ocr_data.get("median_online")
    tier_label = "T4 超大场" if (med_on or 0) >= 2000 else ("T3 中大场" if (med_on or 0) >= 500 else ("T2 中腰场" if (med_on or 0) >= 100 else "T1 小场"))
    all_sms = [s for s in av_data["smile_sec"] if s is not None]
    smile_mean = round(float(np.mean(all_sms)), 3) if all_sms else 0.05
    face_rate = round(float(np.mean(av_data["face_sec"])), 3)
    addr_per100 = round(addr_cnt_all / max(1, total_chars) * 100.0, 2)
    part_per100 = round(part_cnt_all / max(1, total_chars) * 100.0, 2)
    dialogue_ratio = round(min(0.85, (addr_cnt_all + q_cnt) / max(1, len(unified_utts)) * 1.6), 3)

    today_str = datetime.date.today().strftime("%m-%d")
    meta = dict(
        id=sid, emo_id=sid, name=name, date=today_str, basename=video_path.name,
        dur_s=round(float(n_sec), 1), live_s=n_sec, biz_ok=1 if valid_ms else 0, text_valid=1 if unified_utts else 0,
        median_online=med_on, net_pct=ocr_data.get("net_pct"), orders_pm=ocr_data.get("orders_pm"),
        conv=round(ocr_data["orders_pm"] / (med_on / 1000.0), 2) if (ocr_data.get("orders_pm") and med_on) else None,
        v4_score=None, v4_grade="", scene_id=1, scene_name="跨平台自动入库",
        people="主播", gender="", age="", look="跨平台自动抽帧建档", outfit="", goods=product,
        crowd=crowd, fit="A", fit_num=3, fit_note="跨平台一键引擎自动分析入库",
        product_size=2, sticker_density=1, framing="中景",
        face_rate=face_rate, second_face_rate=0.0, max_noface_s=0,
        smile_mean=smile_mean, duchenne_mean=round(smile_mean * 0.65, 3), duchenne_ratio=0.65,
        expr_mean=round(smile_mean * 1.35, 3), eye_contact_rate=round(min(0.95, face_rate * 0.85), 3),
        motion_mean=round(float(np.mean(av_data["motion_sec"])), 2),
        f0_med=round(float(np.median([x for x in av_data["f0_sec"] if x])), 1) if any(av_data["f0_sec"]) else 220.0,
        pause_ratio=round(float(np.mean(av_data["pause_flags"])), 3),
        r3_vs_r1_vh=r3_vs_r1, cps_live=mean_cps, pace_ratio=1.0,
        addr_per100=addr_per100, particle_per100=part_per100,
        urge_per100=round(urge_cnt_all / max(1, total_chars) * 100.0, 2),
        dialogue_ratio=dialogue_ratio, entries_pm=ocr_data.get("entries_pm"), inflow_pm_avg=inflow_avg,
        gap_min_cnt=len(gap_ms), valid_min_cnt=len(valid_ms), gap_rate_pct=gap_rate, max_gap_mins=1 if gap_ms else 0,
        orders_total=ocr_data.get("orders_total"), trend_tag=trend_tag, crowd_fit_tag="基本匹配",
        is_new=True, product=product, price=price, scene="跨平台一键分析入库", visual_note="由跨平台引擎自动生成核心要点与场景打光测光",
        ocr_warn="", text_fixed=False, tier_label=tier_label,
        gap_mins=len(gap_ms), valid_mins=len(valid_ms), high_flow_gap_cnt=high_flow_gap_cnt,
        peak_orders=peaks[0]["orders"] if peaks else None, peak_span=peaks[0]["span"] if peaks else "",
        v5_score=v5_score, deep_pitch_pct=func_stats[1]["pct"], idle_pct=func_stats[3]["pct"], price_urge_pct=func_stats[2]["pct"],
    )

    # 默认开播前 4 句话 + 可选 DeepSeek 增强
    lt_item = compute_lighting_v21(sid, meta, av_data["keyframes"])
    se_item = compute_scene_elements_local(sid, meta, av_data["keyframes"], lt_item=lt_item, kb=kb)
    llm_res = enhance_with_llm(meta, boards, gaps_out, unified_utts, kb=kb, lt_item=lt_item)
    if llm_res and isinstance(llm_res.get("pre_live_tips"), list) and len(llm_res["pre_live_tips"]) >= 4:
        pre_tips = []
        secs_def = [peaks[0]["t0"] if peaks else 60, int(n_sec * 0.68), peaks[0]["t0"] if peaks else 180, 30]
        for idx_t, t_obj in enumerate(llm_res["pre_live_tips"][:4]):
            s_t = secs_def[idx_t]
            pre_tips.append(dict(
                cat=clean_display_text(t_obj.get("cat", "核心建议")), tone=t_obj.get("tone", "tip"),
                sec=s_t, btn_lbl=f"{fmt_t(s_t)} 跳播",
                headline=clean_display_text(t_obj.get("headline", "")), detail=clean_display_text(t_obj.get("detail", "")),
            ))
        macro_hl = clean_display_text(llm_res.get("macro_headline") or f"整场{trend_tag}，深度讲品占比 {meta['deep_pitch_pct']:.0f}%")
    else:
        miss_list = [it for b in boards for it in b["items"] if it["tier"] in ("无", "漏讲")]
        pre_tips = [
            dict(cat="流量承接", tone="ok" if gap_rate == 0 else "warn", sec=gaps_out[0]["t0"] if gaps_out else 60,
                 btn_lbl=f"{fmt_t(gaps_out[0]['t0'])} 看断单" if gaps_out else "1:00 看节奏",
                 headline="全程零空窗承接稳健" if gap_rate == 0 else f"重点排查断单时段（空窗率 {gap_rate}%）",
                 detail="保持当前每轮短收口节奏。" if gap_rate == 0 else f"全片共 {len(gap_ms)} 分钟 0 单，建议在断单前补适用人群痛点与单日算账。"),
            dict(cat="状态把控", tone="ok" if r3_vs_r1 >= -2 else "warn", sec=int(n_sec * 0.68), btn_lbl=f"{fmt_t(int(n_sec*0.68))} 后段",
                 headline=f"三段走势：{trend_tag}（后程能量变化 {r3_vs_r1:+.1f}）",
                 detail=f"全片语速 {mean_cps} 字/秒、微笑均值 {smile_mean}、出镜率 {round(face_rate*100)}%。"),
            dict(cat="促单节奏", tone="ok" if meta["deep_pitch_pct"] >= 25 else "tip", sec=peaks[0]["t0"] if peaks else 180, btn_lbl="看讲品配比",
                 headline=f"深度讲品 {meta['deep_pitch_pct']:.0f}% / 开价促单 {meta['price_urge_pct']:.0f}% / 答疑 {meta['idle_pct']:.0f}%",
                 detail="建议保持深度讲品 ≥ 25%，答疑后及时拉回卖点或链接收口。"),
            dict(cat="卖点与画面调优", tone="tip" if miss_list else "ok", sec=30, btn_lbl="0:30 建议插入",
                 headline=f"优先补齐未讲项「{miss_list[0]['short']}」" if miss_list else "12 项话术要点覆盖齐全",
                 detail=clean_display_text(miss_list[0]["speak_tip"]) if miss_list else "继续放大同维度量化对比与单日零花钱算账。"),
        ]
        macro_hl = f"整场{trend_tag} · 深度讲品 {meta['deep_pitch_pct']:.0f}% · 话术得分 {v5_score} 分"

    meta["top_tip"] = pre_tips[0]["headline"]
    macro_analysis = build_structured_macro_analysis(
        meta, r_scores, gap_analysis, peaks, boards,
        existing_ma=dict(headline=macro_hl, trend_tag=trend_tag, trend_color=trend_color, crowd_fit_tag=meta["crowd_fit_tag"], crowd_fit_color="#4c6b8a", round_scores=r_scores),
    )

    merged_sess = dict(
        id=sid, emo_id=sid, meta=meta, pre_live_tips=pre_tips, macro_analysis=macro_analysis,
        series=unified_series, minute_stats=minute_stats, func_spans=func_spans, anchor_hits=anchor_hits,
        high_segs=[], noface_segs=[], gap_analysis=gap_analysis, peaks=peaks, rounds=rounds_out,
        flow_match=None, func_stats=func_stats, emo_functions=[], boards=boards, ext_dimensions=[],
        keyframes=av_data["keyframes"], utts=unified_utts,
        reliable_checks=build_reliable_check_items(meta),
        direct_optimizations=build_direct_optimizations(meta, boards, gap_analysis, peaks, lt_item=lt_item, se_item=se_item, kb=kb),
        best_design_ref=resolve_best_design_ref(meta),
    )
    # 真实业务循环轮次切分（与情绪前/中/后三段衰减解耦）
    biz_rounds = segment_business_rounds(merged_sess)
    merged_sess["biz_rounds"] = biz_rounds
    meta["biz_round_cnt"] = len(biz_rounds)
    meta["avg_round_min"] = round(sum(r["dur_min"] for r in biz_rounds) / max(1, len(biz_rounds)), 1)

    # 写入单场 sessions_js/{sid}.js
    out_js = SITE_ROOT / "data" / "sessions_js" / f"{sid}.js"
    out_js.write_text(
        f'window.__UNIFIED_SESS = window.__UNIFIED_SESS || {{}};\nwindow.__UNIFIED_SESS["{sid}"] = '
        + json.dumps(merged_sess, ensure_ascii=False, separators=(",", ":"))
        + ";\n",
        encoding="utf-8",
    )

    # 更新 overview.js
    ov["sessions"] = [s for s in ov["sessions"] if s["id"] != sid] + [meta]
    ov["sessions"].sort(key=lambda x: x["id"])
    ov["total_sessions"] = len(ov["sessions"])
    ov["biz_sessions"] = sum(1 for s in ov["sessions"] if (s.get("valid_mins") or 0) > 0)
    ov["total_valid_mins"] = sum(int(s.get("valid_mins") or 0) for s in ov["sessions"])
    ov["total_gap_mins"] = sum(int(s.get("gap_mins") or 0) for s in ov["sessions"])
    if ov["total_valid_mins"] > 0:
        ov["overall_gap_rate"] = round(ov["total_gap_mins"] / ov["total_valid_mins"] * 100.0, 1)
    ov_path.write_text("window.__UNIFIED_OV = " + json.dumps(ov, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")

    # 打光 v2.1 并更新 lighting_kb.js
    if lt_item:
        lt["sessions_31"][sid] = lt_item
        if lt.get("kpis"):
            lt["kpis"][0]["val"] = f"{ov['total_sessions']} 场 · 多帧"
            lt["kpis"][3]["label"] = f"{ov['total_sessions']} 场单页统一拆为「话术 / 情绪 / 场景 / 要素」"
        lt_path.write_text("window.__LIGHTING_KB = " + json.dumps(lt, ensure_ascii=False, indent=2) + ";\n", encoding="utf-8")

    # 场景要素与布局（B2 本地规则引擎，半身桌播实物展示专项）并合入 scene_elements_kb.js
    if se_item:
        merge_scene_elements_kb(sid, se_item)
        print(f"  [场景要素 B2] 本地规则完成：{se_item['tier']}（{se_item['pass_cnt']}绿/{se_item['fail_cnt']}红 · 核心UI遮挡 {se_item['metrics']['max_ui_overlap_pct']}%）")

    # 同步 index.html 顶部总场次徽章
    idx_p = SITE_ROOT / "index.html"
    if idx_p.exists():
        h = idx_p.read_text(encoding="utf-8")
        h = re.sub(r'<span class="tg y">\d+ 场样本库</span>', f'<span class="tg y">{ov["total_sessions"]} 场样本库</span>', h)
        h = re.sub(r'<span class="sb-cnt">6维\+\d+场</span>', f'<span class="sb-cnt">6维+{ov["total_sessions"]}场</span>', h)
        h = re.sub(r'<span id="sbCountLbl">\d+ 场</span>', f'<span id="sbCountLbl">{ov["total_sessions"]} 场</span>', h)
        idx_p.write_text(h, encoding="utf-8")

    # 压缩网页秒开版 MP4
    out_mp4 = None
    if not skip_compress:
        out_mp4 = compress_web_video(video_path, ffmpeg)

    print(f"\n✅ 场次 {sid} ({name}) 分析与合并全部完成！")
    print(f"   - 网站总场次已更新为：{ov['total_sessions']} 场")
    if out_mp4:
        print(f"   - 网页播放压缩视频已生成：{out_mp4}")
    print("   - 下一步：1) 把压缩视频拖进网页 upload.html (videos/)；2) GitHub Desktop 点 Commit -> Push，30 秒刷新全员网站！")


def _walk_clean_data(obj, skip_keys=()):
    if isinstance(obj, dict):
        return {k: (v if k in skip_keys else _walk_clean_data(v, skip_keys)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk_clean_data(v, skip_keys) for v in obj]
    if isinstance(obj, str):
        return clean_display_text(obj)
    return obj


def re_evaluate_sessions(sids: list, kb_path: Path = None):
    """使用最新 kb_rules.json 对已入库场次重新跑规则打分、光学阈值复核、同类型标杆对照与结构化诊断升级。"""
    kb = load_kb_rules(kb_path)
    ov_path = SITE_ROOT / "data" / "overview.js"
    lt_path = SITE_ROOT / "data" / "lighting_kb.js"
    se_path = SITE_ROOT / "data" / "scene_elements_kb.js"
    ov = load_js_var(ov_path)
    lt = load_js_var(lt_path)
    se_kb_cur = load_js_var(se_path) if se_path.exists() else {"sessions": {}}
    lt_th = kb.get("lighting_rules", {}).get("thresholds", {})
    emo_th = kb.get("emotion_rules", {}).get("thresholds", {})

    if len(sids) == 1 and str(sids[0]).lower() == "all":
        sids = sorted(p.stem for p in (SITE_ROOT / "data" / "sessions_js").glob("*.js"))

    print(f"\n启动 KB-as-Code 重评与内核升级 | 规则源: {kb.get('version')} ({KB_RULES_PATH.name}) | 目标场次: {len(sids)} 场")
    summary = []
    for sid in sids:
        sid = str(sid).strip().zfill(2)
        sess_path = SITE_ROOT / "data" / "sessions_js" / f"{sid}.js"
        if not sess_path.exists():
            print(f"  跳过 {sid}：未找到 {sess_path}")
            continue
        D = load_js_var(sess_path)
        meta = D["meta"]
        utts = D.get("utts", [])
        dur_min = max(0.5, float(meta.get("dur_s") or 600) / 60.0)

        old_v5 = meta.get("v5_score")
        # 1) 严格用 kb_rules.json 重算 12 话术要点
        boards, new_v5 = score_anchors_from_kb(kb, utts, dur_min)
        flat_anchors = [it for b in boards for it in b["items"]]
        D["boards"] = boards
        D["anchors"] = flat_anchors
        meta["v5_score"] = new_v5
        meta["kb_rules_version"] = kb.get("version")

        # 2) 用 kb_rules.json 最新光学阈值复核打光定档、改法与最优直播间参考
        lt_item = lt.get("sessions_31", {}).get(sid)
        old_lt_tier = lt_item.get("tier") if lt_item else None
        if lt_item and lt_item.get("pixel_metrics"):
            pm = lt_item["pixel_metrics"]
            bg_good = pm.get("bg_lum", 0) >= float(lt_th.get("bg_lum_good", 170)) and pm.get("bg_sat", 99) <= float(lt_th.get("bg_sat_good", 26))
            bg_bad = pm.get("bg_lum", 200) < float(lt_th.get("bg_lum_bad", 125)) or pm.get("bg_sat", 0) >= float(lt_th.get("bg_sat_bad", 42))
            face_good = pm.get("face_lum", 0) >= float(lt_th.get("face_lum_good", 170))
            face_bad = pm.get("face_lum", 200) < float(lt_th.get("face_lum_bad", 148))
            if bg_good and face_good:
                lt_item["tier"], lt_item["tier_cls"] = "标杆档（命中有效特征）", "g"
            elif bg_bad and face_bad:
                lt_item["tier"], lt_item["tier_cls"] = "重点整改档（背暗/高饱和+面暗）", "r"
            elif bg_bad:
                lt_item["tier"], lt_item["tier_cls"] = "待调优档（背景偏暗或高饱和）", "y" if face_good else "r"
            else:
                lt_item["tier"], lt_item["tier_cls"] = "稳健档（可微调）", "y"
            fixes = []
            if pm.get("bg_sat", 0) >= float(lt_th.get("bg_sat_bad", 42)):
                fixes.append(f"优先降背景饱和度（实测 {pm['bg_sat']} ≥ {lt_th.get('bg_sat_bad',42)}，撤掉红墙与杂乱贴片）")
            if pm.get("bg_lum", 200) < float(lt_th.get("bg_lum_good", 170)):
                fixes.append(f"补亮背景环境光（实测 {pm['bg_lum']} < {lt_th.get('bg_lum_good',170)}）")
            if pm.get("face_lum", 200) < float(lt_th.get("face_lum_good", 170)):
                fixes.append(f"前移柔光主灯提亮纯肤（实测 {pm['face_lum']} < {lt_th.get('face_lum_good',170)}）")
            if pm.get("contrast", 1.5) > float(lt_th.get("contrast_bad", 2.08)):
                fixes.append(f"柔化主光降光比（实测 {pm['contrast']} > {lt_th.get('contrast_bad',2.08)}）")
            lt_item["fix"] = "；".join(fixes) if fixes else "本场光学物理指标已全部达标，保持现有布光机位即可。"
            lt_item["kb_rules_version"] = kb.get("version")
            lt_item["best_design_ref"] = resolve_best_design_ref(meta)
            lt_item = _walk_clean_data(lt_item)
            lt["sessions_31"][sid] = lt_item

        # 3) 同类型标杆对照
        bench_diff = eval_benchmark_diff_from_kb(kb, meta, boards, lt_item)
        D["benchmark_eval"] = bench_diff
        meta["benchmark_sid"] = bench_diff.get("benchmark_sid")

        # 4) 分点化断单时段与结构化走势/人群匹配
        ga = enrich_gap_analysis(D.get("gap_analysis") or {})
        D["gap_analysis"] = ga
        gaps = ga.get("gaps") or []
        D["macro_analysis"] = build_structured_macro_analysis(
            meta, (D.get("macro_analysis") or {}).get("round_scores") or [],
            ga, D.get("peaks") or [], boards, existing_ma=D.get("macro_analysis"),
        )
        D["reliable_checks"] = build_reliable_check_items(meta)
        se_item = (se_kb_cur.get("sessions") or {}).get(sid)
        if not se_item and se_path.exists():
            se_item = compute_scene_elements_local(sid, meta, D.get("keyframes", []), lt_item=lt_item, kb=kb)
            if se_item:
                merge_scene_elements_kb(sid, se_item)
        D["direct_optimizations"] = build_direct_optimizations(
            meta, boards, ga, D.get("peaks") or [], lt_item=lt_item, se_item=se_item, kb=kb,
        )
        D["best_design_ref"] = resolve_best_design_ref(meta)

        # 5) 刷新离线开播前 4 句话
        top3 = bench_diff.get("top3_actions", [])
        miss_list = [it for it in flat_anchors if it["tier"] == "无"]
        first_sec = int(gaps[0]["t0"]) if gaps else (int(utts[0]["t0"]) if utts else 0)
        D["pre_live_tips"] = [
            dict(
                cat="标杆对照 · 动作1", tone="warn" if top3 and top3[0]["prio"] >= 85 else "ok",
                sec=first_sec, btn_lbl="对标复盘",
                headline=top3[0]["title"] if top3 else "保持当前优势节奏",
                detail=f"{top3[0]['cmp']}｜{top3[0]['act']}" if top3 else ""
            ),
            dict(
                cat="标杆对照 · 动作2", tone="warn" if len(top3) > 1 and top3[1]["prio"] >= 80 else "tip",
                sec=first_sec, btn_lbl="查看详情",
                headline=top3[1]["title"] if len(top3) > 1 else "巩固核心话术要点",
                detail=f"{top3[1]['cmp']}｜{top3[1]['act']}" if len(top3) > 1 else ""
            ),
            dict(
                cat="标杆对照 · 动作3", tone="tip",
                sec=first_sec, btn_lbl="节奏参考",
                headline=top3[2]["title"] if len(top3) > 2 else "拉开讲品与促单语速音量落差",
                detail=f"{top3[2]['cmp']}｜{top3[2]['act']}" if len(top3) > 2 else ""
            ),
            dict(
                cat="卖点与画面调优", tone="warn" if len(miss_list) >= 2 else "ok",
                sec=int(utts[min(5, len(utts)-1)]["t0"]) if utts else 0, btn_lbl="手卡补充",
                headline=(f"补齐 {len(miss_list)} 项未讲要点：" + "、".join(it["short"] for it in miss_list[:3])) if miss_list else "12 项话术要点全覆盖，重点加深 80 分例证",
                detail=clean_display_text((miss_list[0]["speak_tip"] or miss_list[0]["visual_tip"]) if miss_list else f"深度讲品 {meta.get('deep_pitch_pct')}%（标准≥{emo_th.get('deep_pitch_min_pct',25)}%），保持手卡配合。")
            ),
        ]

        # 6) 同步刷新真实业务循环轮次并做全域展示文案清洗（保留 utts 原话与 series 不误改）
        biz_rounds = segment_business_rounds(D)
        D["biz_rounds"] = biz_rounds
        meta["biz_round_cnt"] = len(biz_rounds)
        meta["avg_round_min"] = round(sum(r["dur_min"] for r in biz_rounds) / max(1, len(biz_rounds)), 1)
        D["meta"] = _walk_clean_data(meta, skip_keys=("basename",))
        D = _walk_clean_data(D, skip_keys=("utts", "series", "basename"))

        # 7) Dry-run 生成并落盘由 KB 驱动的 LLM Prompt
        prompt_txt = build_llm_prompt_from_kb(kb, D["meta"], boards, gaps, utts, lt_item=lt_item, bench_diff=bench_diff)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        prompt_file = WORK_DIR / f"prompt_dryrun_{sid}.txt"
        prompt_file.write_text(prompt_txt, encoding="utf-8")

        sess_path.write_text(
            f'window.__UNIFIED_SESS = window.__UNIFIED_SESS || {{}};\nwindow.__UNIFIED_SESS["{sid}"] = '
            + json.dumps(D, ensure_ascii=False, separators=(",", ":")) + ";\n",
            encoding="utf-8",
        )
        for s_ov in ov.get("sessions", []):
            if s_ov["id"] == sid:
                s_ov["v5_score"] = new_v5
                s_ov["benchmark_sid"] = bench_diff.get("benchmark_sid")
                s_ov["kb_rules_version"] = kb.get("version")
                s_ov["trend_tag"] = D["meta"].get("trend_tag", s_ov.get("trend_tag"))
                s_ov["crowd_fit_tag"] = D["meta"].get("crowd_fit_tag", s_ov.get("crowd_fit_tag"))

        rec = dict(
            sid=sid, name=meta["name"], tier=meta.get("tier_label"),
            benchmark=f"{bench_diff.get('benchmark_sid')} {bench_diff.get('benchmark_name')}",
            old_v5=old_v5, new_v5=new_v5,
            good_cnt=sum(1 for it in flat_anchors if it["tier"] == "良好"),
            mid_cnt=sum(1 for it in flat_anchors if it["tier"] == "及格"),
            miss_cnt=len(miss_list),
            old_lt=old_lt_tier, new_lt=lt_item.get("tier") if lt_item else None,
            top3=[f"[{x['dim']}] {x['title']} ({x['cmp']})" for x in top3],
            prompt_chars=len(prompt_txt), prompt_file=str(prompt_file),
        )
        summary.append(rec)
        print(f"  [{sid} {meta['name']}] 对标={rec['benchmark']} | 话术: {old_v5}->{new_v5} (良{rec['good_cnt']}/及{rec['mid_cnt']}/缺{rec['miss_cnt']}) | 优化组={len(D['direct_optimizations'])} | 核验={len(D['reliable_checks'])}项")

    ov = _walk_clean_data(ov, skip_keys=("basename",))
    lt = _walk_clean_data(lt, skip_keys=("orig_img", "f1_mask_img", "clean_img", "img"))
    ov_path.write_text("window.__UNIFIED_OV = " + json.dumps(ov, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")
    lt_path.write_text("window.__LIGHTING_KB = " + json.dumps(lt, ensure_ascii=False, indent=2) + ";\n", encoding="utf-8")
    print(f"重评与全库内核升级完成！已同步写回 sessions_js / overview.js / lighting_kb.js")
    return summary


def rebuild_all_business_rounds():
    """为全库所有场次统一重算真实业务循环轮次（biz_rounds），保留原有情绪前/中/后三段（round_scores）不变。"""
    ov_path = SITE_ROOT / "data" / "overview.js"
    ov = load_js_var(ov_path)
    sess_dir = SITE_ROOT / "data" / "sessions_js"
    print("\n🔄 开始为全库场次批量生成真实业务循环轮次（biz_rounds）...")
    ov_map = {s["id"]: s for s in ov.get("sessions", [])}
    for p in sorted(sess_dir.glob("*.js")):
        D = load_js_var(p)
        sid = D["meta"]["id"]
        biz_rounds = segment_business_rounds(D)
        D["biz_rounds"] = biz_rounds
        avg_m = round(sum(r["dur_min"] for r in biz_rounds) / len(biz_rounds), 1) if biz_rounds else None
        D["meta"]["biz_round_cnt"] = len(biz_rounds)
        D["meta"]["avg_round_min"] = avg_m
        p.write_text(
            f'window.__UNIFIED_SESS = window.__UNIFIED_SESS || {{}};\nwindow.__UNIFIED_SESS["{sid}"] = '
            + json.dumps(D, ensure_ascii=False, separators=(",", ":")) + ";\n",
            encoding="utf-8",
        )
        if sid in ov_map:
            ov_map[sid]["biz_round_cnt"] = len(biz_rounds)
            ov_map[sid]["avg_round_min"] = avg_m
            ov_map[sid]["biz_rounds_reliable"] = bool(biz_rounds)
        if biz_rounds:
            ord_sum = sum(r["orders"] for r in biz_rounds if r["orders"] is not None)
            comp_ok = sum(1 for r in biz_rounds if r["comp_cls"] == "g")
            print(f"  ✅ {sid} {D['meta']['name']:18s} | {len(biz_rounds):2d}轮(均{avg_m:3.1f}m) | 闭环 {comp_ok}/{len(biz_rounds)} | 单数 {ord_sum} vs {D['meta'].get('orders_total')}")
        else:
            print(f"  🚫 {sid} {D['meta']['name']:18s} | 不硬切 ({D['meta'].get('biz_rounds_note','')})")
    ov_path.write_text("window.__UNIFIED_OV = " + json.dumps(ov, ensure_ascii=False, separators=(",", ":")) + ";\n", encoding="utf-8")
    print("🎉 全库真实业务循环轮次刷新完成！")


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="抖音直播复盘系统 · 跨平台一键分析引擎（KB-as-Code）")
    parser.add_argument("video", nargs="?", help="待分析的视频文件路径（留空则自动扫描 analyzer/input/）")
    parser.add_argument("--name", default="", help="场次显示名称（如：东方甄选·辅酶Q10）")
    parser.add_argument("--product", default="直播主推商品", help="主品名称")
    parser.add_argument("--price", default="直播间专享价", help="价格机制")
    parser.add_argument("--crowd", default="目标消费人群", help="目标人群")
    parser.add_argument("--skip-compress", action="store_true", help="跳过 540p 网页视频压缩")
    parser.add_argument("--re-evaluate", default="", help="使用最新 data/kb_rules.json 重评指定场次（逗号分隔，或填 all 全量升级）")
    parser.add_argument("--upgrade-all", action="store_true", help="使用最新判断内核批量重评并升级全库所有场次")
    parser.add_argument("--test-scene-el", default="", help="干跑测试本地 B2 场景要素规则引擎（逗号分隔场次，如 07,15,22,28,33，不写盘）")
    parser.add_argument("--rebuild-rounds", action="store_true", help="为全库所有场次批量生成真实业务循环轮次 biz_rounds")
    parser.add_argument("--kb-rules", default="", help="可选：指定自定义 kb_rules.json 路径")
    args = parser.parse_args()

    if args.test_scene_el.strip():
        kb = load_kb_rules(Path(args.kb_rules) if args.kb_rules else None)
        lt = load_js_var(SITE_ROOT / "data" / "lighting_kb.js")
        for raw_sid in [x.strip() for x in args.test_scene_el.split(",") if x.strip()]:
            sid = raw_sid.zfill(2)
            D = load_js_var(SITE_ROOT / "data" / "sessions_js" / f"{sid}.js")
            res = compute_scene_elements_local(sid, D["meta"], D.get("keyframes", []), lt_item=lt.get("sessions_31", {}).get(sid), kb=kb)
            if res:
                m = res["metrics"]
                print(f"[{sid} {res['name']}] adapted={res['adapted']} | {res['tier']} ({res['pass_cnt']}G/{res['mid_cnt']}Y/{res['fail_cnt']}R) | R={res['rules']} | occ={m['max_ui_overlap_pct']}% | diff={m['prod_face_diff']} | over={m['prod_overexp_pct']}%")
                print(f"   Top1动作: {res['top3_actions'][0]}")
        return

    if args.rebuild_rounds:
        rebuild_all_business_rounds()
        return

    if args.upgrade_all:
        re_evaluate_sessions(["all"], kb_path=Path(args.kb_rules) if args.kb_rules else None)
        return

    if args.re_evaluate.strip():
        sids = [x.strip() for x in args.re_evaluate.split(",") if x.strip()]
        re_evaluate_sessions(sids, kb_path=Path(args.kb_rules) if args.kb_rules else None)
        return

    videos = []
    if args.video:
        videos = [Path(args.video).resolve()]
    else:
        videos = sorted([p for p in INPUT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".mp4", ".mov", ".mkv")])

    if not videos:
        print(f"📂 未找到待分析视频！请先把直播录屏 (.MP4/.MOV) 放进文件夹：\n   {INPUT_DIR}")
        sys.exit(0)

    for vp in videos:
        nm = args.name.strip()
        prod = args.product
        prc = args.price
        if not nm and sys.stdin.isatty():
            print(f"\n发现新视频：{vp.name}")
            nm = input("请输入场次名称（如 品牌名·产品名，直接回车默认用文件名）: ").strip()
            p_in = input("请输入主品与价格（可直接回车跳过）: ").strip()
            if p_in:
                prod = p_in
        if not nm:
            nm = vp.stem[:24]
        analyze_one_video(vp, nm, prod, prc, args.crowd, skip_compress=args.skip_compress)


if __name__ == "__main__":
    main()
