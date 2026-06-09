#!/usr/bin/env python3
import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ.get("HIRE_DASHBOARD_ROOT", str(Path(__file__).resolve().parent.parent)))
OUT = ROOT / ".automation_tmp"
CLI = ROOT / "lark-cli"
MAX_WORKERS = 3
PAGE_SIZE = 100
OUT.mkdir(parents=True, exist_ok=True)
LEVEL_FILE = OUT / "level_canonical.json"
DEFAULT_LEVELS = ["1-1", "1-2", "1-3", "2-1", "2-2", "2-3", "3-1", "3-2", "3-3", "4", "4-1", "校招"]
LEVEL_CANONICAL = json.loads(LEVEL_FILE.read_text()) if LEVEL_FILE.exists() else DEFAULT_LEVELS
CANONICAL_LEVELS = [x for x in LEVEL_CANONICAL if x not in {"校招", "未设置"}]
TEST_TITLE_RE = re.compile(r"test|测试|\(test|（test|demo", re.I)


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def run_json(args, retries=2):
    cmd = [str(CLI), *args]
    last = None
    for attempt in range(retries + 1):
        p = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True)
        if p.returncode == 0:
            try:
                return json.loads(p.stdout)
            except json.JSONDecodeError as e:
                raise RuntimeError(f"invalid json from {' '.join(args)}: {e}\nstdout={p.stdout[:500]}")
        last = p
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"command failed: {' '.join(args)}\nstdout={last.stdout[:1000]}\nstderr={last.stderr[:1000]}")


def write_jsonl(path, rows):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    tmp.replace(path)


def write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(path)


def i18n_name(obj):
    if not obj:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        if "zh_cn" in obj or "en_us" in obj:
            return obj.get("zh_cn") or obj.get("en_us") or ""
        return i18n_name(obj.get("name")) or obj.get("zh_name") or obj.get("en_name") or ""
    return ""


def unix_seconds(v):
    if v in (None, ""):
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    return n // 1000 if n > 10_000_000_000 else n


def extract_application(api):
    app = (api.get("data") or {}).get("application") or {}
    stage = app.get("stage") or {}
    source = app.get("resume_source_info") or {}
    source_name = i18n_name(source.get("name"))
    return {
        "ok": api.get("code") == 0,
        "application_id": app.get("id"),
        "talent_id": app.get("talent_id"),
        "job_id": app.get("job_id"),
        "active_status": app.get("active_status"),
        "delivery_type": app.get("delivery_type"),
        "create_time": unix_seconds(app.get("create_time")),
        "modify_time": unix_seconds(app.get("modify_time")),
        "stage_id": stage.get("id"),
        "stage": stage.get("zh_name") or stage.get("name") or "",
        "stage_en_name": stage.get("en_name") or "",
        "stage_type": stage.get("type"),
        "stage_time_list": app.get("stage_time_list") or [],
        "resume_source_id": app.get("resume_source_id") or source.get("id"),
        "resume_source_type": source.get("resume_source_type"),
        "resume_source_name": source_name,
        "resume_source_name_i18n": source.get("name") or {},
        "website_resume_source": app.get("website_resume_source"),
        "application_preferred_city_list": app.get("application_preferred_city_list") or [],
        "talent_attachment_resume_id": app.get("talent_attachment_resume_id"),
        "raw_keys": sorted(app.keys()),
    }


def fetch_application_ids(update_start):
    ids = []
    token = ""
    page = 0
    while True:
        args = [
            "hire", "+application-list", "--as", "bot", "--page-size", str(PAGE_SIZE),
            "--updated-start-time", str(update_start),
        ]
        if token:
            args.extend(["--page-token", token])
        env = run_json(args)
        if not env.get("ok"):
            raise RuntimeError(f"application-list not ok: {env}")
        data = env.get("data") or {}
        ids.extend(data.get("items") or [])
        page += 1
        if page % 5 == 0:
            log(f"application-list pages={page}, ids={len(ids)}")
        if not data.get("has_more"):
            break
        token = data.get("page_token") or ""
        if not token:
            raise RuntimeError("application-list has_more=true but no page_token")
    return ids


def fetch_application_detail(app_id):
    api = run_json(["api", "GET", f"/open-apis/hire/v1/applications/{app_id}", "--as", "bot"])
    if api.get("code") != 0:
        raise RuntimeError(f"application detail failed {app_id}: {api}")
    return extract_application(api)


def person(node):
    if not node:
        return {"id": "", "name": "", "raw_name": {}}
    return {"id": node.get("id") or "", "name": i18n_name(node.get("name")), "raw_name": node.get("name") or {}}


def level_name(node):
    if not node:
        return ""
    if isinstance(node, str):
        return node
    return i18n_name(node.get("name")) or node.get("value") or ""


def expand_levels(min_level, max_level):
    lo = min_level or ""
    hi = max_level or ""
    if not lo or not hi or lo == "未设置" or hi == "未设置":
        return ["未设置"], "canonical_min_max"
    if lo not in CANONICAL_LEVELS or hi not in CANONICAL_LEVELS:
        return ["未设置"], "canonical_min_max"
    i, j = CANONICAL_LEVELS.index(lo), CANONICAL_LEVELS.index(hi)
    if i > j:
        i, j = j, i
    return CANONICAL_LEVELS[i:j + 1], "canonical_min_max"


def extract_job(job_id, api):
    detail = ((api.get("data") or {}).get("job_detail") or {})
    basic = detail.get("basic_info") or {}
    recruiter = person(detail.get("recruiter") or basic.get("recruiter"))
    assistants = [person(x) for x in (detail.get("assistant_list") or [])]
    managers = [person(x) for x in (detail.get("hiring_manager_list") or [])]
    subject = basic.get("subject") or {}
    dept = basic.get("department") or {}
    min_level_node = basic.get("min_job_level") or {}
    max_level_node = basic.get("max_job_level") or {}
    min_level = level_name(min_level_node)
    max_level = level_name(max_level_node)
    levels, source = expand_levels(min_level, max_level)
    return {
        "job_id": job_id,
        "ok": api.get("code") == 0,
        "title": basic.get("title") or "",
        "active_status": basic.get("active_status"),
        "process_type": basic.get("process_type"),
        "process_id": basic.get("process_id") or "",
        "process_name": i18n_name(basic.get("process_name")),
        "subject_id": subject.get("id"),
        "subject_name": i18n_name(subject.get("name")),
        "department_id": dept.get("id"),
        "department_name": i18n_name(dept.get("name")),
        "recruiter_id": recruiter["id"],
        "recruiter_name": recruiter["name"] or (f"HR-{recruiter['id'][-6:]}" if recruiter["id"] else "未指派"),
        "recruiter_raw": recruiter,
        "assistant_list": assistants,
        "assistant_names": [x["name"] for x in assistants if x["name"]],
        "hiring_manager_list": managers,
        "hiring_manager_names": [x["name"] for x in managers if x["name"]],
        "job_level_min": min_level,
        "job_level_max": max_level,
        "job_level_min_id": min_level_node.get("id") if isinstance(min_level_node, dict) else None,
        "job_level_max_id": max_level_node.get("id") if isinstance(max_level_node, dict) else None,
        "raw_detail_keys": sorted(detail.keys()),
        "raw_basic_keys": sorted(basic.keys()),
        "job_level_list": levels,
        "job_level_source": source,
    }


def fetch_jobs_list():
    rows = []
    token = ""
    page = 0
    while True:
        params = {"page_size": 20, "user_id_type": "open_id"}
        if token:
            params["page_token"] = token
        api = run_json(["api", "GET", "/open-apis/hire/v1/jobs", "--params", json.dumps(params), "--as", "bot"])
        if api.get("code") != 0:
            raise RuntimeError(f"job list failed: {api}")
        data = api.get("data") or {}
        rows.extend(data.get("items") or [])
        page += 1
        if page % 10 == 0:
            log(f"job-list pages={page}, jobs={len(rows)}")
        if not data.get("has_more"):
            break
        token = data.get("page_token") or ""
        if not token:
            raise RuntimeError("job-list has_more=true but no page_token")
    return rows


def fetch_job_detail(job_id):
    api = run_json(["api", "GET", f"/open-apis/hire/v1/jobs/{job_id}/get_detail", "--as", "bot"])
    if api.get("code") != 0:
        raise RuntimeError(f"job detail failed {job_id}: {api}")
    return extract_job(job_id, api)


def extract_talent(talent_id, api):
    talent = ((api.get("data") or {}).get("talent") or {})
    basic = talent.get("basic_info") or {}
    return {
        "talent_id": talent_id,
        "ok": api.get("code") == 0,
        "name": basic.get("name") or "",
        "email": basic.get("email") or "",
        "mobile": basic.get("mobile") or "",
        "mobile_code": basic.get("mobile_code") or "",
        "created_at": unix_seconds(basic.get("create_time")),
        "modify_time": basic.get("modify_time"),
        "raw_keys": sorted(talent.keys()),
    }


def fetch_talent_detail(talent_id):
    api = run_json(["api", "GET", f"/open-apis/hire/v1/talents/{talent_id}", "--as", "bot"])
    if api.get("code") != 0:
        raise RuntimeError(f"talent detail failed {talent_id}: {api}")
    return extract_talent(talent_id, api)


def parallel_fetch(label, items, fn):
    out = []
    total = len(items)
    done = 0
    started = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futs = {ex.submit(fn, item): item for item in items}
        for fut in concurrent.futures.as_completed(futs):
            item = futs[fut]
            out.append(fut.result())
            done += 1
            if done % 100 == 0 or done == total:
                elapsed = time.time() - started
                log(f"{label}: {done}/{total} ({elapsed:.1f}s)")
    return out


def stage_path(stage):
    s = stage or ""
    path = ["投递"]
    if any(x in s for x in ["面试", "笔试", "Offer", "待入职", "已入职"]):
        path.append("进入面试")
    if any(x in s for x in ["Offer", "待入职", "已入职"]):
        path.append("Offer沟通")
    if "已入职" in s:
        path.append("入职")
    return path


def channel_category(t):
    return {
        10000: "内推",
        10001: "猎头",
        10002: "内部来源",
        10003: "第三方招聘网站",
        10005: "线下来源",
        10006: "其他",
        10007: "外部推荐",
        10009: "实习生转正",
    }.get(t, "其他")


def business_line(subject_name):
    if subject_name == "TapTap":
        return "TapTap"
    if subject_name == "心动":
        return "心动"
    return "其他"


def load_dept_mapping():
    path = OUT / "dept_l1_mapping_proposal.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return data.get("mapping") or {}


def dept_info(job, mapping):
    leaf_id = job.get("department_id") or ""
    leaf_name = job.get("department_name") or "未设置"
    m = mapping.get(leaf_name) or {}
    l1 = m.get("l1_name") or ("TapTap" if job.get("subject_name") == "TapTap" else "心动" if job.get("subject_name") == "心动" else leaf_name)
    l2 = m.get("l2_name") or leaf_name
    return {
        "dept_top_id": m.get("l1_id") or l1,
        "dept_top_name": l1,
        "dept_leaf_id": leaf_id,
        "dept_leaf_name": leaf_name,
        "dept_l1_id": m.get("l1_id") or l1,
        "dept_l1_name": l1,
        "dept_l2_id": m.get("l2_id") or l2,
        "dept_l2_name": l2,
        "dept_l3_id": leaf_id,
        "dept_l3_name": leaf_name,
        "dept_full_path": f"{l1}/{l2}",
    }


def build_record(app, job, talent, dept_map):
    t = app.get("resume_source_type")
    source_name = app.get("resume_source_name") or "其他"
    rec = {
        "application_id": app.get("application_id"),
        "talent_id": app.get("talent_id"),
        "talent_name": (talent or {}).get("name") or "",
        "create_time": app.get("create_time"),
        "stage": app.get("stage") or "",
        "stage_path": stage_path(app.get("stage")),
        "stage_time_list": app.get("stage_time_list") or [],
        "onboard_duration_days": None,
        "channel_category": channel_category(t),
        "channel_leaf": source_name,
        "resume_source_type": t,
        "job_id": app.get("job_id"),
        "job_title": job.get("title") or "",
        "process_type": job.get("process_type"),
        "process_name": job.get("process_name") or ("社招流程" if job.get("process_type") == 1 else "校招流程" if job.get("process_type") == 2 else ""),
        "job_level_list": job.get("job_level_list") or ["未设置"],
        "job_level_source": job.get("job_level_source") or "canonical_min_max",
        **dept_info(job, dept_map),
        "recruiter_user_id": job.get("recruiter_id") or "",
        "recruiter_name": job.get("recruiter_name") or "未指派",
        "recruiter_name_source": "hire_job_get_detail.recruiter.name",
        "assistant_names": job.get("assistant_names") or [],
        "hiring_manager_names": job.get("hiring_manager_names") or [],
        "business_line": business_line(job.get("subject_name")),
        "business_line_source": "hire_subject_via_get_detail",
        "subject_id": job.get("subject_id"),
        "subject_name": job.get("subject_name"),
    }
    return rec


def test_title(title):
    return bool(TEST_TITLE_RE.search(title or ""))


def main():
    start_ts = int(time.time()) - 365 * 86400
    prev_records = [json.loads(l) for l in (OUT / "hire_full_year.jsonl").open()] if (OUT / "hire_full_year.jsonl").exists() else []
    prev_hr = json.loads((OUT / "hr_active_jobs.json").read_text()) if (OUT / "hr_active_jobs.json").exists() else {}
    log(f"update_start_time={start_ts}")

    app_ids = fetch_application_ids(start_ts)
    write_json(OUT / "hire_full_year_app_ids.json", app_ids)
    log(f"application ids total={len(app_ids)}")

    raw_apps_path = OUT / "hire_full_year_detail_raw.jsonl"
    apps = []
    if raw_apps_path.exists():
        cached = [json.loads(l) for l in raw_apps_path.open() if l.strip()]
        cached_ids = {x.get("application_id") for x in cached}
        if len(cached) == len(app_ids) and cached_ids == set(app_ids):
            apps = cached
            log(f"reuse existing application detail raw={len(apps)}")
    if not apps:
        apps = parallel_fetch("application detail", app_ids, fetch_application_detail)
        apps.sort(key=lambda x: (x.get("modify_time") or 0, x.get("application_id") or ""), reverse=True)
        write_jsonl(raw_apps_path, apps)

    app_job_ids = {a.get("job_id") for a in apps if a.get("job_id")}
    jobs_list = fetch_jobs_list()
    write_jsonl(OUT / "hire_jobs_list_raw.jsonl", jobs_list)
    active_job_ids = {j.get("id") for j in jobs_list if j.get("active_status") == 1 and j.get("id")}
    all_job_ids = sorted(app_job_ids | active_job_ids)
    log(f"job ids: from_apps={len(app_job_ids)}, active_from_list={len(active_job_ids)}, union={len(all_job_ids)}")

    jobs = parallel_fetch("job get_detail", all_job_ids, fetch_job_detail)
    jobs_by_id = {j["job_id"]: j for j in jobs if j.get("ok")}
    excluded_jobs = {jid: j for jid, j in jobs_by_id.items() if test_title(j.get("title"))}
    jobs_kept = [j for j in jobs if j.get("job_id") not in excluded_jobs]
    jobs_kept.sort(key=lambda x: x.get("job_id") or "")
    write_jsonl(OUT / "hire_jobs_detail.jsonl", jobs_kept)

    job_summary_rows = []
    for j in jobs_kept:
        job_summary_rows.append({
            "job_id": j.get("job_id"),
            "job_title": j.get("title"),
            "active_status": j.get("active_status"),
            "process_type": j.get("process_type"),
            "process_name": j.get("process_name"),
            "job_department_id": j.get("department_id"),
            "job_department": j.get("department_name"),
            "recruiter_user_id": j.get("recruiter_id"),
            "recruiter_name": j.get("recruiter_name"),
            "job_level_min": j.get("job_level_min"),
            "job_level_max": j.get("job_level_max"),
            "job_level_list": j.get("job_level_list"),
            "job_level_source": j.get("job_level_source"),
            "subject_id": j.get("subject_id"),
            "subject_name": j.get("subject_name"),
        })
    write_jsonl(OUT / "hire_jobs.jsonl", job_summary_rows)
    write_json(OUT / "excluded_test_jobs.json", {
        "excluded_job_count": len(excluded_jobs),
        "excluded_application_count": sum(1 for a in apps if a.get("job_id") in excluded_jobs),
        "jobs": [{"job_id": jid, "title": j.get("title"), "active_status": j.get("active_status"), "recruiter_name": j.get("recruiter_name")} for jid, j in excluded_jobs.items()],
    })

    talent_ids = sorted({a.get("talent_id") for a in apps if a.get("talent_id") and a.get("job_id") not in excluded_jobs})
    talents = parallel_fetch("talent detail", talent_ids, fetch_talent_detail)
    talents_by_id = {t["talent_id"]: t for t in talents if t.get("ok")}
    talents.sort(key=lambda x: x.get("talent_id") or "")
    write_jsonl(OUT / "hire_talents.jsonl", talents)

    dept_map = load_dept_mapping()
    records = []
    missing_job = 0
    for app in apps:
        if app.get("job_id") in excluded_jobs:
            continue
        job = jobs_by_id.get(app.get("job_id"))
        if not job:
            missing_job += 1
            continue
        records.append(build_record(app, job, talents_by_id.get(app.get("talent_id")), dept_map))
    records.sort(key=lambda x: (x.get("create_time") or 0, x.get("application_id") or ""), reverse=True)
    write_jsonl(OUT / "hire_full_year.jsonl", records)

    compact = {}
    app_counts = defaultdict(lambda: Counter())
    for r in records:
        c = app_counts[r["job_id"]]
        c["apps"] += 1
        if "面试" in r["stage_path"]:
            c["interview"] += 1
        if r.get("stage") == "笔试":
            c["bishi"] += 1
        if "Offer沟通" in r["stage_path"]:
            c["offer"] += 1
        if "入职" in r["stage_path"]:
            c["onboard"] += 1
    hr_active = {}
    for j in jobs_kept:
        jid = j.get("job_id")
        if j.get("active_status") == 1:
            uid = j.get("recruiter_id") or "unassigned"
            h = hr_active.setdefault(uid, {"recruiter_name": j.get("recruiter_name") or "未指派", "count": 0, "count_shehui": 0, "count_xiaozhao": 0})
            h["count"] += 1
            if j.get("process_type") == 1:
                h["count_shehui"] += 1
            elif j.get("process_type") == 2:
                h["count_xiaozhao"] += 1
        compact[jid] = {
            "title": j.get("title"),
            "process_type": j.get("process_type"),
            "active": j.get("active_status") == 1,
            "active_status": j.get("active_status"),
            "recruiter_id": j.get("recruiter_id"),
            "recruiter_name": j.get("recruiter_name"),
            "dept": j.get("department_name"),
            "biz": business_line(j.get("subject_name")),
            "apps": app_counts[jid]["apps"],
            "interview": app_counts[jid]["interview"],
            "bishi": app_counts[jid]["bishi"],
            "offer": app_counts[jid]["offer"],
            "onboard": app_counts[jid]["onboard"],
        }
    write_json(OUT / "hire_jobs_compact.json", compact)
    write_json(OUT / "hr_active_jobs.json", dict(sorted(hr_active.items(), key=lambda kv: kv[1]["recruiter_name"])))
    write_json(OUT / "level_canonical.json", LEVEL_CANONICAL)

    prev_app_count = len(prev_records)
    prev_hr_names = {v.get("recruiter_name") for v in prev_hr.values()}
    new_hr_names = {v.get("recruiter_name") for v in hr_active.values()}
    report = {
        "update_start_time": start_ts,
        "application_detail_count_raw": len(apps),
        "application_count_after_test_exclusion": len(records),
        "previous_application_count": prev_app_count,
        "application_delta": len(records) - prev_app_count,
        "job_ids_from_applications": len(app_job_ids),
        "active_job_ids_from_job_list": len(active_job_ids),
        "job_detail_count_after_test_exclusion": len(jobs_kept),
        "talent_count": len(talents),
        "hr_count": len(hr_active),
        "previous_hr_count": len(prev_hr),
        "test_job_count": len(excluded_jobs),
        "test_application_count": sum(1 for a in apps if a.get("job_id") in excluded_jobs),
        "missing_job_records": missing_job,
        "new_hr_names": sorted(new_hr_names - prev_hr_names),
        "removed_hr_names": sorted(prev_hr_names - new_hr_names),
        "stage_distribution": Counter(r.get("stage") for r in records),
        "process_distribution": Counter(str(r.get("process_type")) for r in records),
    }
    write_json(OUT / "hire_refresh_report.json", report)
    log("refresh complete")
    print(json.dumps(report, ensure_ascii=False, indent=2, default=dict))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"FAILED: {e}")
        raise
