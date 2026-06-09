#!/usr/bin/env python3
"""Build a standalone recruiting dashboard HTML from local JSON/JSONL data."""
import json
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("HIRE_DATA_DIR", REPO_ROOT / "examples" / "sample_data")).resolve()
OUT = Path(os.environ.get("HIRE_DASHBOARD_OUT", REPO_ROOT / "dist" / "hire-dashboard.html")).resolve()
OUT.parent.mkdir(parents=True, exist_ok=True)
TEMPLATE = Path(__file__).parent / "template.html"

records_new = [json.loads(l) for l in (DATA_DIR / "hire_full_year.jsonl").open() if l.strip()]
# 用去重后的版本(虽然 dedupe report 显示无重叠,但带有 source_label='moka系统导出' 标记)
hist_file = DATA_DIR / "historical_synthetic_records_deduped.jsonl"
if not hist_file.exists():
    hist_file = DATA_DIR / "historical_synthetic_records.jsonl"
records_hist = [json.loads(l) for l in hist_file.open() if l.strip()]
records = records_new + records_hist
print(f"records: new={len(records_new)}, hist={len(records_hist)}, total={len(records)}")
active_jobs = json.load((DATA_DIR / "hr_active_jobs.json").open())
level_canonical = json.load((DATA_DIR / "level_canonical.json").open())
jobs_compact = json.load((DATA_DIR / "hire_jobs_compact.json").open())
dept_leaders_file = DATA_DIR / "dept_leaders.json"
dept_leaders = json.load(dept_leaders_file.open()) if dept_leaders_file.exists() else {}
new_referrers_file = DATA_DIR / "new_system_referrers.jsonl"
new_system_referrers = [json.loads(l) for l in new_referrers_file.open() if l.strip()] if new_referrers_file.exists() else []

# 旧系统历史数据 (2026 H1 社招+校招)
HIST_DIR = DATA_DIR / "historical_data"
hist_hr_shehui = json.load((HIST_DIR / "historical_hr_offer_summary.json").open())   # 社招 HR 聚合
hist_offer_detail_shehui = json.load((HIST_DIR / "historical_offer_detail.json").open())
hist_onboard_3plus = json.load((HIST_DIR / "historical_onboard_3plus.json").open())
hist_referral_by_job = json.load((HIST_DIR / "historical_referral_by_job.json").open())
hist_referral_detail = json.load((HIST_DIR / "historical_referral_detail.json").open())
hist_referrers_full_file = HIST_DIR / "all_referrers_full.jsonl"
hist_referrers_full = [json.loads(l) for l in hist_referrers_full_file.open() if l.strip()] if hist_referrers_full_file.exists() else []
hist_hr_xiaozhao = json.load((HIST_DIR / "historical_xiaozhao_hr_summary.json").open())  # 校招 HR 聚合
hist_offer_detail_xiaozhao = json.load((HIST_DIR / "historical_xiaozhao_offer_detail.json").open())

def truthy(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip() in {"是", "true", "True", "1", "已入职"}

def parse_year(v):
    if not v:
        return None
    s = str(v)
    if len(s) >= 4 and s[:4].isdigit():
        return int(s[:4])
    return None

def historical_process_breakdown():
    rows = []
    for r in hist_offer_detail_shehui:
        year = parse_year(r.get("offer_sent") or r.get("recruit_start") or r.get("expected_onboard")) or 2026
        rows.append((year, "社招", r))
    for r in hist_offer_detail_xiaozhao:
        year = parse_year(r.get("offer_sent") or r.get("recruit_start") or r.get("expected_onboard")) or 2026
        rows.append((year, "校招/实习", r))

    out = defaultdict(lambda: {
        "formal_offer": 0, "formal_onboard": 0,
        "campus_offer": 0, "campus_onboard": 0,
        "intern_offer": 0, "intern_onboard": 0,
    })
    for year, process, row in rows:
        title = str(row.get("job_title") or "")
        is_campus = process == "校招/实习"
        is_intern = is_campus or "实习" in title
        prefix = "campus" if is_campus else "formal"
        out[year][f"{prefix}_offer"] += 1
        if truthy(row.get("onboarded")):
            out[year][f"{prefix}_onboard"] += 1
        if is_intern:
            out[year]["intern_offer"] += 1
            if truthy(row.get("onboarded")):
                out[year]["intern_onboard"] += 1
    return {str(k): dict(v) for k, v in sorted(out.items())}

def historical_referral_breakdown():
    out = defaultdict(lambda: {"formal": 0, "campus": 0, "intern": 0, "onboard": 0, "onboard_intern": 0})
    for r in hist_referrers_full:
        source = str(r.get("source_file") or "")
        title = str(r.get("job_title") or "")
        year = parse_year(r.get("offer_sent") or r.get("referral_time") or r.get("created_at")) or (2025 if "2025" in source else 2026)
        is_campus = "校招" in source
        is_intern = is_campus or "实习" in title
        if is_campus:
            out[year]["campus"] += 1
        else:
            out[year]["formal"] += 1
        if is_intern:
            out[year]["intern"] += 1
        if truthy(r.get("onboarded")) or "已入职" in str(r.get("stage") or ""):
            out[year]["onboard"] += 1
            if is_intern:
                out[year]["onboard_intern"] += 1
    return {str(k): dict(v) for k, v in sorted(out.items())}

historical_meta = {
    "offer_scope": "sent_offer",
    "offer_scope_label": "已发送 Offer",
    "offer_scope_note": "历史 HR 聚合与 offer 明细中的 offer_count 来自已发送 Offer；进入 Offer 阶段但未实际发送的记录可在 synthetic 数据中标记为 offer_pending。",
    "process_breakdown": historical_process_breakdown(),
    "referral_breakdown": historical_referral_breakdown(),
    "historical_referral_process_split_available": False,
}

# 同人异写映射,按需添加
HR_ALIASES = {}
def normalize_hr_name(name):
    return HR_ALIASES.get(name, name)

# 把别名也合并到 hist_hr_summary / by_sender / by_recruiter
def merge_aliases(d):
    out = {}
    for k, v in d.items():
        nk = normalize_hr_name(k)
        if nk not in out:
            out[nk] = dict(v) if isinstance(v, dict) else v
        else:
            # 同名合并(数值字段叠加)
            if isinstance(v, dict):
                for kk, vv in v.items():
                    if isinstance(vv, (int, float)) and isinstance(out[nk].get(kk), (int, float)):
                        out[nk][kk] = out[nk][kk] + vv
    return out

hist_hr_shehui = merge_aliases(hist_hr_shehui)
hist_hr_xiaozhao = merge_aliases(hist_hr_xiaozhao)

# 合并社招+校招成统一的 hr_combined: {name: {shehui: {...}, xiaozhao: {...}}}
hist_hr_combined = {}
all_hr_names = set(hist_hr_shehui.keys()) | set(hist_hr_xiaozhao.keys())
for name in all_hr_names:
    s = hist_hr_shehui.get(name, {})
    x = hist_hr_xiaozhao.get(name, {})
    hist_hr_combined[name] = {
        "shehui": {
            "offer": s.get("offer_count", 0),
            "onboard": s.get("onboard_count", 0),
            "interview": s.get("interview_count", 0),
            "high_level_offer": s.get("offer_total_high_level", 0),
            "jobs": s.get("jobs_count", 0),
            "pending": s.get("pending_onboard_count", 0),
        } if s else None,
        "xiaozhao": {
            "offer": x.get("offer_count", 0),
            "onboard": x.get("onboard_count", 0),
            "interview": x.get("interview_count", 0),
            "high_level_offer": x.get("offer_total_high_level", 0),
            "jobs": x.get("jobs_count", 0),
            "pending": x.get("pending_onboard_count", 0),
        } if x else None,
    }

# Map recruiter -> primary dept (use mode of dept_l2_name across their jobs)
from collections import Counter, defaultdict
hr_dept = defaultdict(Counter)
hr_biz = defaultdict(Counter)
for r in records:
    uid = r.get("recruiter_user_id")
    if uid:
        hr_dept[uid][r.get("dept_l2_name") or "未设置"] += 1
        hr_biz[uid][r.get("business_line") or "其他"] += 1

hr_meta = {}
for uid, info in active_jobs.items():
    dept_top = hr_dept[uid].most_common(1)
    biz_top = hr_biz[uid].most_common(1)
    hr_meta[uid] = {
        "name": info["recruiter_name"],
        "active_jobs": info["count"],
        "active_jobs_shehui": info.get("count_shehui", 0),
        "active_jobs_xiaozhao": info.get("count_xiaozhao", 0),
        "primary_dept": dept_top[0][0] if dept_top else "未设置",
        "primary_business": biz_top[0][0] if biz_top else "其他",
    }

payload = {
    "records": records,
    "hr_meta": hr_meta,
    "level_canonical": level_canonical,
    "jobs_compact": jobs_compact,
    "dept_leaders": dept_leaders,
    "new_system_referrers": new_system_referrers,
    "historical": {
        "period_label": "2026 上半年(旧系统)",
        "hr_combined": hist_hr_combined,
        "hr_shehui": hist_hr_shehui,
        "hr_xiaozhao": hist_hr_xiaozhao,
        "offer_detail_shehui": hist_offer_detail_shehui,
        "offer_detail_xiaozhao": hist_offer_detail_xiaozhao,
        "onboard_3plus": hist_onboard_3plus,
        "referral_by_job": hist_referral_by_job,
        "referral_detail": hist_referral_detail,
        "referrers_full": hist_referrers_full,
        "meta": historical_meta,
    },
    "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
}

template = TEMPLATE.read_text()
output = template.replace("%DATA%", json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
OUT.write_text(output)
print(f"Wrote {len(output):,} bytes ({len(records)} records, {len(hr_meta)} HR) → {OUT}")
