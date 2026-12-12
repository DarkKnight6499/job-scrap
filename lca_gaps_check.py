"""Report-only read of candidate campus boards (LCA coverage gaps at tracked firms)."""
import job_scout

CANDIDATES = [
    {"name": "Nomura Campus", "ats": "tal", "host": "nomuracampus.tal.net", "vacancies": [n]} for n in range(1, 7)
] + [
    {"name": "Nomura Campus (board page)", "ats": "tal", "host": "nomuracampus.tal.net", "vacancies": [n],
     "board_path": "vx/lang-en-GB/mobile-0/brand-2/candidate/jobboard/vacancy/{n}/adv/"} for n in range(1, 7)
] + [
    {"name": "Blackstone Campus", "ats": "workday", "host": "blackstone.wd1.myworkdayjobs.com", "tenant": "blackstone", "site": "Blackstone_Campus_Careers"},
    {"name": "Wellington Management Campus", "ats": "workday", "host": "wellington.wd5.myworkdayjobs.com", "tenant": "wellington", "site": "Campus"},
    {"name": "AllianceBernstein Campus", "ats": "workday", "host": "abglobal.wd1.myworkdayjobs.com", "tenant": "abglobal", "site": "abcampuscareers"},
]

for c in CANDIDATES:
    try:
        jobs, complete = job_scout.FETCH[c["ats"]](c)
        sample = "; ".join(f"{j.get('title')} [{j.get('location')}]" for j in jobs[:6])
        print(f"OK {c['name']} {c.get('vacancies', c.get('site'))} | {len(jobs)} jobs | complete={complete} | {sample}")
    except Exception as e:
        print(f"FAIL {c['name']} {c.get('vacancies', c.get('site'))} | {type(e).__name__}: {str(e)[:200]}")
