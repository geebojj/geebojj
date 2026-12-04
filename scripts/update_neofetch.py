"""Update dark_mode.svg, light_mode.svg, streak.svg, and productive_time.svg from GitHub telemetry."""

from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import html
import json
import math
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

REST_API = "https://api.github.com"
GRAPHQL_URL = f"{REST_API}/graphql"
MANILA_TZ = dt.timezone(dt.timedelta(hours=8))
ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE_FILE = ROOT / "cache" / "loc_cache.json"
NEOFETCH_SVGS = (ROOT / "dark_mode.svg", ROOT / "light_mode.svg")
STREAK_SVG = ROOT / "streak.svg"
PRODUCTIVE_SVG = ROOT / "productive_time.svg"
LANGUAGES_SVG = ROOT / "languages.svg"
CONTRIB_3D_SVG = ROOT / "profile-3d-contrib" / "profile-tokyonight-3d.svg"
LANG_COLORS = {
    "JavaScript": "#F1E05A",
    "Python": "#3572A5",
    "HTML": "#E34C26",
    "CSS": "#563D7C",
    "PHP": "#4F5D95",
    "TypeScript": "#3178C6",
    "Shell": "#89E051",
    "PowerShell": "#012456",
}
SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)


def http_json(url: str, token: str | None = None, payload: dict | None = None) -> dict | list:
    """Perform a GET or POST JSON request against GitHub APIs."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "geebojj-neofetch-telemetry",
    }
    if token:
        headers["Authorization"] = f"bearer {token}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub HTTP {exc.code}: {detail}") from exc


def graphql(token: str, query: str, variables: dict | None = None) -> dict:
    """Execute a GitHub GraphQL v4 query."""
    body = http_json(GRAPHQL_URL, token=token, payload={"query": query, "variables": variables or {}})
    if isinstance(body, dict) and "errors" in body:
        raise RuntimeError(f"GraphQL error: {body['errors']}")
    return body["data"]


def format_uptime(created_iso: str, now: dt.datetime | None = None) -> str:
    """Compute human-readable account uptime (years, months, days)."""
    start = dt.datetime.fromisoformat(created_iso.replace("Z", "+00:00")).date()
    today = (now or dt.datetime.now(MANILA_TZ)).date()

    years = today.year - start.year
    months = today.month - start.month
    days = today.day - start.day
    if days < 0:
        months -= 1
        prev_month = today.month - 1 or 12
        prev_year = today.year if today.month > 1 else today.year - 1
        days += calendar.monthrange(prev_year, prev_month)[1]
    if months < 0:
        years -= 1
        months += 12

    def unit(val: int, name: str) -> str:
        return f"{val} {name}{'s' if val != 1 else ''}"

    cake = " 🎂" if months == 0 and days == 0 else ""
    return f"{unit(years, 'year')}, {unit(months, 'month')}, {unit(days, 'day')}{cake}"


def fetch_user_overview(token: str, username: str) -> tuple[dict, bool]:
    """Fetch user node ID, creation date, followers, and whether viewer PAT is active."""
    viewer_query = """
    query {
      viewer {
        login
        id
        createdAt
        followers { totalCount }
      }
    }"""
    try:
        viewer = graphql(token, viewer_query)["viewer"]
        if viewer.get("login", "").lower() == username.lower():
            return viewer, True
    except RuntimeError as exc:
        print(f"viewer query unavailable ({exc}); falling back to user(login:)")

    user_query = """
    query($login: String!) {
      user(login: $login) {
        id
        createdAt
        followers { totalCount }
      }
    }"""
    return graphql(token, user_query, {"login": username})["user"], False


def compute_streaks(
    day_counts: dict[dt.date, int], today: dt.date | None = None
) -> dict[str, str | int]:
    """Calculate current and longest non-zero contribution streaks."""
    ref_today = today or dt.datetime.now(MANILA_TZ).date()
    dates = sorted(d for d in day_counts if d <= ref_today)
    if not dates:
        return {
            "curr_len": 0,
            "curr_range": "No contributions",
            "long_len": 0,
            "long_range": "-",
        }

    # Longest streak across all history
    long_len = 0
    long_start: dt.date | None = None
    long_end: dt.date | None = None
    run_len = 0
    run_start: dt.date | None = None
    prev_d: dt.date | None = None

    for d in dates:
        if day_counts[d] > 0:
            if prev_d is not None and (d - prev_d).days == 1 and run_len > 0:
                run_len += 1
            else:
                run_len = 1
                run_start = d
            if run_len >= long_len:
                long_len = run_len
                long_start = run_start
                long_end = d
        else:
            run_len = 0
            run_start = None
        prev_d = d

    # Current streak: anchor on today if > 0, else yesterday (grace window before today's commit)
    yesterday = ref_today - dt.timedelta(days=1)
    if day_counts.get(ref_today, 0) > 0:
        curr_end: dt.date | None = ref_today
    elif day_counts.get(yesterday, 0) > 0:
        curr_end = yesterday
    else:
        curr_end = None

    curr_len = 0
    curr_start: dt.date | None = None
    if curr_end is not None:
        cursor = curr_end
        while day_counts.get(cursor, 0) > 0:
            curr_len += 1
            curr_start = cursor
            cursor -= dt.timedelta(days=1)

    def fmt_date(d: dt.date, include_year: bool = False) -> str:
        fmt = "%b %d, %Y" if include_year else "%b %d"
        # Avoid leading zero on day across Linux/Windows (%#d vs %-d)
        return d.strftime(fmt).replace(" 0", " ")

    def fmt_range(start: dt.date | None, end: dt.date | None) -> str:
        if start is None or end is None:
            return "No active streak"
        if start == end:
            return fmt_date(start, include_year=(start.year != ref_today.year))
        diff_year = start.year != end.year or end.year != ref_today.year
        return f"{fmt_date(start, diff_year)} - {fmt_date(end, diff_year)}"

    return {
        "curr_len": curr_len,
        "curr_range": fmt_range(curr_start, curr_end),
        "long_len": long_len,
        "long_range": fmt_range(long_start, long_end),
    }


def fetch_contribution_calendar(
    token: str, username: str, created_iso: str, use_viewer: bool
) -> tuple[int, dict[str, str | int]]:
    """Fetch full multi-year contribution calendar and derive totals + streak metrics."""
    start_year = int(created_iso[:4])
    current_year = dt.datetime.now(MANILA_TZ).year
    root_field = "viewer" if use_viewer else "user(login: $login)"
    vars_decl = "$from: DateTime!, $to: DateTime!" if use_viewer else "$login: String!, $from: DateTime!, $to: DateTime!"
    query = f"""
    query({vars_decl}) {{
      {root_field} {{
        contributionsCollection(from: $from, to: $to) {{
          contributionCalendar {{
            totalContributions
            weeks {{
              contributionDays {{
                date
                contributionCount
              }}
            }}
          }}
        }}
      }}
    }}"""
    total = 0
    day_counts: dict[dt.date, int] = {}
    for year in range(start_year, current_year + 1):
        variables = {"from": f"{year}-01-01T00:00:00Z", "to": f"{year}-12-31T23:59:59Z"}
        if not use_viewer:
            variables["login"] = username
        data = graphql(token, query, variables)
        owner_obj = data["viewer"] if use_viewer else data["user"]
        cal = owner_obj["contributionsCollection"]["contributionCalendar"]
        total += int(cal["totalContributions"])
        for week in cal["weeks"]:
            for day in week["contributionDays"]:
                d = dt.date.fromisoformat(day["date"])
                day_counts[d] = max(day_counts.get(d, 0), int(day["contributionCount"]))

    streak = compute_streaks(day_counts)
    start_dt = dt.datetime.fromisoformat(created_iso.replace("Z", "+00:00")).date()
    streak["since_label"] = start_dt.strftime("%b %d, %Y").replace(" 0", " ") + " - Present"
    return total, streak


def fetch_repositories_rest(token: str, username: str, affiliations: list[str]) -> tuple[list[dict], bool]:
    """Paginate repositories via REST API (/user/repos for PAT, /users/{u}/repos for public)."""
    aff_param = ",".join(a.lower() for a in affiliations)
    try:
        repos: list[dict] = []
        page_num = 1
        while True:
            batch = http_json(f"{REST_API}/user/repos?per_page=100&page={page_num}&affiliation={aff_param}", token=token)
            if not batch:
                break
            for r in batch:
                repos.append(
                    {
                        "nameWithOwner": r["full_name"],
                        "isPrivate": bool(r.get("private", False)),
                        "pushedAt": r.get("pushed_at", ""),
                        "stargazers": {"totalCount": int(r.get("stargazers_count", 0))},
                        "defaultBranchRef": None,
                    }
                )
            if len(batch) < 100:
                break
            page_num += 1
        return repos, False
    except RuntimeError as exc:
        if "HTTP 403" not in str(exc) and "Resource not accessible" not in str(exc):
            raise
        print("Authenticated /user/repos scoped out; using public /users/ repos fallback")

    if affiliations != ["OWNER"]:
        return [], True
    public_repos: list[dict] = []
    page_num = 1
    while True:
        batch = http_json(f"{REST_API}/users/{urllib.parse.quote(username)}/repos?per_page=100&page={page_num}")
        if not batch:
            break
        for r in batch:
            public_repos.append(
                {
                    "nameWithOwner": r["full_name"],
                    "isPrivate": False,
                    "pushedAt": r.get("pushed_at", ""),
                    "stargazers": {"totalCount": int(r.get("stargazers_count", 0))},
                    "defaultBranchRef": None,
                }
            )
        if len(batch) < 100:
            break
        page_num += 1
    return public_repos, True


def fetch_repositories(token: str, username: str, affiliations: list[str], use_viewer: bool) -> tuple[list[dict], bool]:
    """Paginate repositories via GraphQL (viewer for PAT, user for fallback), then REST fallback."""
    root_field = "viewer" if use_viewer else "user(login: $login)"
    vars_decl = "$affiliations: [RepositoryAffiliation!], $cursor: String" if use_viewer else "$login: String!, $affiliations: [RepositoryAffiliation!], $cursor: String"
    query = f"""
    query({vars_decl}) {{
      {root_field} {{
        repositories(first: 60, after: $cursor, ownerAffiliations: $affiliations) {{
          pageInfo {{ hasNextPage endCursor }}
          nodes {{
            nameWithOwner
            isPrivate
            pushedAt
            stargazers {{ totalCount }}
            defaultBranchRef {{
              target {{
                ... on Commit {{
                  history {{ totalCount }}
                }}
              }}
            }}
          }}
        }}
      }}
    }}"""
    nodes: list[dict] = []
    cursor = None
    try:
        while True:
            variables = {"affiliations": affiliations, "cursor": cursor}
            if not use_viewer:
                variables["login"] = username
            data = graphql(token, query, variables)
            page = (data["viewer"] if use_viewer else data["user"])["repositories"]
            nodes.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
        return nodes, False
    except RuntimeError as exc:
        msg = str(exc)
        if "Resource not accessible" not in msg and "HTTP 403" not in msg:
            raise
        print(f"GraphQL repositories scoped out ({affiliations}); trying REST fallback")
        return fetch_repositories_rest(token, username, affiliations)


def manila_hour(iso_timestamp: str | None) -> int | None:
    if not iso_timestamp:
        return None
    return dt.datetime.fromisoformat(iso_timestamp.replace("Z", "+00:00")).astimezone(MANILA_TZ).hour


def fetch_repo_loc_graphql(
    token: str, name_with_owner: str, user_id: str
) -> tuple[int, int, list[int], dict[str, dict[str, str | int]]]:
    """Sum additions, deletions, Asia/Manila commit hours, and repo languages via GraphQL."""
    owner, repo = name_with_owner.split("/", 1)
    query = """
    query($owner: String!, $repo: String!, $cursor: String) {
      repository(owner: $owner, name: $repo) {
        languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node { name color }
          }
        }
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, after: $cursor) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  author { user { id } }
                  authoredDate
                  additions
                  deletions
                }
              }
            }
          }
        }
      }
    }"""
    additions = 0
    deletions = 0
    hours = [0] * 24
    langs: dict[str, dict[str, str | int]] = {}
    cursor = None
    while True:
        repo_data = graphql(token, query, {"owner": owner, "repo": repo, "cursor": cursor})["repository"]
        if cursor is None:
            for edge in (repo_data.get("languages") or {}).get("edges", []):
                node = edge["node"]
                langs[node["name"]] = {
                    "size": int(edge["size"]),
                    "color": node.get("color") or LANG_COLORS.get(node["name"], "#70A5FD"),
                }
        branch = repo_data["defaultBranchRef"]
        if not branch:
            break
        history = branch["target"]["history"]
        for commit in history["nodes"]:
            author_user = (commit.get("author") or {}).get("user")
            if author_user and author_user.get("id") == user_id:
                additions += commit["additions"]
                deletions += commit["deletions"]
                hr = manila_hour(commit.get("authoredDate"))
                if hr is not None:
                    hours[hr] += 1
        if not history["pageInfo"]["hasNextPage"]:
            break
        cursor = history["pageInfo"]["endCursor"]
    return additions, deletions, hours, langs


def fetch_repo_loc_rest(
    name_with_owner: str, username: str, token: str | None = None
) -> tuple[int, int, list[int], dict[str, dict[str, str | int]]]:
    """Fallback REST LOC, commit-hour, and language-byte counter."""
    additions = 0
    deletions = 0
    hours = [0] * 24
    raw_langs = http_json(f"{REST_API}/repos/{name_with_owner}/languages", token=token)
    langs = {
        name: {"size": int(sz), "color": LANG_COLORS.get(name, "#70A5FD")}
        for name, sz in (raw_langs.items() if isinstance(raw_langs, dict) else [])
    }
    page = 1
    author = urllib.parse.quote(username)
    while True:
        url = f"{REST_API}/repos/{name_with_owner}/commits?author={author}&per_page=100&page={page}"
        commits = http_json(url, token=token)
        if not commits:
            break
        for entry in commits:
            sha = entry["sha"]
            detail = http_json(f"{REST_API}/repos/{name_with_owner}/commits/{sha}", token=token)
            stats = detail.get("stats") or {}
            additions += int(stats.get("additions", 0))
            deletions += int(stats.get("deletions", 0))
            date_str = ((entry.get("commit") or {}).get("author") or {}).get("date")
            hr = manila_hour(date_str)
            if hr is not None:
                hours[hr] += 1
        if len(commits) < 100:
            break
        page += 1
    return additions, deletions, hours, langs


def repo_key(name: str) -> str:
    """Return a non-reversible SHA-256 key so private repo names never enter public cache files."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]


def display_label(name: str, is_private: bool | None) -> str:
    """Mask private repo names in public GitHub Actions logs."""
    return f"[private:{repo_key(name)[:8]}]" if is_private else name


def fetch_repo_loc(
    token: str | None, name_with_owner: str, user_id: str | None, username: str, label: str
) -> tuple[int, int, list[int], dict[str, dict[str, str | int]]] | None:
    """Try GraphQL first, falling back cleanly to REST if scoped out."""
    if token and user_id:
        try:
            return fetch_repo_loc_graphql(token, name_with_owner, user_id)
        except RuntimeError as exc:
            msg = str(exc)
            if "Resource not accessible" not in msg and "HTTP 403" not in msg and "Could not resolve" not in msg:
                raise
            print(f"GraphQL scoped out for {label}; trying REST fallback")

    candidates = (token, None) if token else (None,)
    for auth in candidates:
        try:
            return fetch_repo_loc_rest(name_with_owner, username, token=auth)
        except RuntimeError as exc:
            if "HTTP 409" in str(exc):
                return 0, 0, [0] * 24, {}
            if "HTTP 403" in str(exc) and auth is not None:
                continue
            print(f"Skipping LOC for {label}: {exc}")
            return None
    return None


def load_cache() -> dict:
    if CACHE_FILE.exists():
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    return {}


def save_cache(cache: dict) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def compute_loc_and_hours(
    token: str | None, repos: list[dict], user_id: str | None, username: str
) -> tuple[int, int, list[int], dict[str, dict[str, str | int]], bool]:
    """Compute cached additions, deletions, commit hours, and byte-weighted languages."""
    cache = load_cache()
    legacy_keys = [k for k in cache if "/" in k]
    dirty = bool(legacy_keys)
    for k in legacy_keys:
        del cache[k]

    total_add = 0
    total_del = 0
    total_hours = [0] * 24
    total_langs: dict[str, dict[str, str | int]] = {}
    partial = False

    for repo in repos:
        name = repo["nameWithOwner"]
        is_private = repo.get("isPrivate")
        label = display_label(name, is_private)
        key = repo_key(name)

        branch = repo.get("defaultBranchRef")
        commit_total = branch["target"]["history"]["totalCount"] if branch and branch.get("target") else 0
        pushed_at = repo.get("pushedAt", "")
        stamp = f"c:{commit_total}" if commit_total > 0 else f"p:{pushed_at}"

        cached = cache.get(key)
        if (
            cached
            and cached.get("stamp") == stamp
            and "hours" in cached
            and "langs" in cached
            and (commit_total > 0 or pushed_at)
        ):
            add, dele, hrs, langs = cached["additions"], cached["deletions"], cached["hours"], cached["langs"]
        else:
            res = fetch_repo_loc(token, name, user_id, username, label)
            if res is None:
                partial = True
                continue
            add, dele, hrs, langs = res
            if commit_total > 0 or pushed_at or (add == 0 and dele == 0):
                cache[key] = {"stamp": stamp, "additions": add, "deletions": dele, "hours": hrs, "langs": langs}
                dirty = True
        print(f"LOC {label}: +{add:,} / -{dele:,} ({sum(hrs)} commits)")
        total_add += add
        total_del += dele
        for i in range(24):
            total_hours[i] += int(hrs[i])
        for lname, linfo in langs.items():
            entry = total_langs.setdefault(lname, {"size": 0, "color": linfo.get("color", "#70A5FD")})
            entry["size"] = int(entry["size"]) + int(linfo["size"])

    if dirty:
        save_cache(cache)
    return total_add, total_del, total_hours, total_langs, partial


def set_tspan(root: ET.Element, element_id: str, text: str) -> None:
    el = root.find(f".//*[@id='{element_id}']")
    if el is not None:
        el.text = text


def justify_dots(root: ET.Element, dots_id: str, value_id: str, value: str, max_chars: int) -> None:
    """Adjust dot-leader length so right-aligned values sit flush at the card margin."""
    set_tspan(root, value_id, value)
    dots_count = max(2, max_chars - len(value))
    set_tspan(root, dots_id, " " + ("." * dots_count) + " ")


def update_neofetch_svg(path: pathlib.Path, stats: dict[str, str | int]) -> None:
    tree = ET.parse(path)
    root = tree.getroot()

    justify_dots(root, "uptime_dots", "uptime_data", str(stats["uptime"]), 47)
    justify_dots(root, "commit_dots", "commit_data", f"{stats['commits']:,}", 13)
    justify_dots(root, "follower_dots", "follower_data", f"{stats['followers']:,}", 12)
    justify_dots(root, "repo_dots", "repo_data", f"{stats['repos']:,}", 7)

    contrib_str = f"{stats['contributed']:,}"
    set_tspan(root, "contrib_data", contrib_str)
    justify_dots(root, "star_dots", "star_data", f"{stats['stars']:,}", 14 - len(contrib_str))

    if not stats.get("loc_partial"):
        loc_str = f"{stats['loc_net']:,}"
        add_str = f"{stats['loc_add']:,}+"
        del_str = f"{stats['loc_del']:,}-"
        set_tspan(root, "loc_data", loc_str)
        set_tspan(root, "loc_add", add_str)
        set_tspan(root, "loc_del", del_str)
        loc_dots = max(2, 33 - len(loc_str) - len(add_str) - len(del_str))
        set_tspan(root, "loc_dots", " " + ("." * loc_dots) + " ")

    tree.write(path, encoding="utf-8", xml_declaration=True)


def render_streak_svg(total_contrib: int, streak: dict[str, str | int]) -> str:
    """Render a 495x220 Tokyo Night GitHub Streak SVG directly from live calendar data."""
    total_str = html.escape(f"{total_contrib:,}")
    since_str = html.escape(str(streak["since_label"]))
    curr_len = html.escape(f"{int(streak['curr_len']):,}")
    curr_range = html.escape(str(streak["curr_range"]))
    long_len = html.escape(f"{int(streak['long_len']):,}")
    long_range = html.escape(str(streak["long_range"]))

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 495 220" width="495" height="220" role="img" aria-label="GitHub Contribution Streak">
  <style>
    .sans {{ font-family: "Segoe UI", ui-sans-serif, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif; }}
  </style>
  <rect x="1" y="1" width="493" height="218" rx="10" fill="#1A1B27" stroke="#292E42" stroke-width="1.5"/>

  <!-- Column Dividers -->
  <line x1="165" y1="30" x2="165" y2="190" stroke="#292E42" stroke-width="1"/>
  <line x1="330" y1="30" x2="330" y2="190" stroke="#292E42" stroke-width="1"/>

  <!-- Total Contributions -->
  <g>
    <text x="82.5" y="92" text-anchor="middle" class="sans" font-size="30" font-weight="700" fill="#C0CAF5">{total_str}</text>
    <text x="82.5" y="128" text-anchor="middle" class="sans" font-size="13.5" font-weight="600" fill="#A9B1D6">Total Contributions</text>
    <text x="82.5" y="156" text-anchor="middle" class="sans" font-size="11.5" fill="#70A5FD">{since_str}</text>
  </g>

  <!-- Current Streak Ring & Flame -->
  <g>
    <circle cx="247.5" cy="78" r="37" fill="none" stroke="#70A5FD" stroke-width="4.5"/>
    <circle cx="247.5" cy="41" r="11" fill="#1A1B27"/>
    <path d="M247.5 29c-2.6 3.5-6 6.4-6 10.2 0 3.4 2.7 6.1 6 6.1s6-2.7 6-6.1c0-3.8-3.4-6.7-6-10.2zm0 13.7c-1.5 0-2.7-1.2-2.7-2.7 0-1.6 1.4-2.9 2.7-4.7 1.3 1.8 2.7 3.1 2.7 4.7 0 1.5-1.2 2.7-2.7 2.7z" fill="#BF91F3"/>
    <text x="247.5" y="90" text-anchor="middle" class="sans" font-size="30" font-weight="700" fill="#C0CAF5">{curr_len}</text>
    <text x="247.5" y="140" text-anchor="middle" class="sans" font-size="14" font-weight="700" fill="#70A5FD">Current Streak</text>
    <text x="247.5" y="164" text-anchor="middle" class="sans" font-size="11.5" fill="#7982A9">{curr_range}</text>
  </g>

  <!-- Longest Streak -->
  <g>
    <text x="412.5" y="92" text-anchor="middle" class="sans" font-size="30" font-weight="700" fill="#C0CAF5">{long_len}</text>
    <text x="412.5" y="128" text-anchor="middle" class="sans" font-size="13.5" font-weight="600" fill="#A9B1D6">Longest Streak</text>
    <text x="412.5" y="156" text-anchor="middle" class="sans" font-size="11.5" fill="#70A5FD">{long_range}</text>
  </g>
</svg>
'''


def nice_tick(raw_max: int) -> int:
    """Choose a clean integer Y-axis step so 4 grid intervals remain exact."""
    target = max(1, math.ceil(raw_max / 4))
    for cand in (1, 2, 5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 150, 200, 250, 500):
        if cand >= target:
            return cand
    return ((target + 99) // 100) * 100


def render_productive_time_svg(hours: list[int], repo_count: int) -> str:
    """Render a 495x220 Tokyo Night Asia/Manila hourly commit distribution SVG."""
    total_commits = sum(hours)
    raw_max = max(hours) if hours else 0
    tick = nice_tick(raw_max)
    y_max = tick * 4

    plot_x = 50.0
    plot_y = 58.0
    plot_w = 420.0
    plot_h = 114.0
    slot_w = plot_w / 24.0
    bar_w = 11.5
    peak_val = max(hours) if hours else 0

    grid_lines = []
    for i in range(5):
        frac = i / 4.0
        gy = plot_y + plot_h * (1.0 - frac)
        val = tick * i
        grid_lines.append(
            f'<line x1="{plot_x:.1f}" y1="{gy:.1f}" x2="{plot_x + plot_w:.1f}" y2="{gy:.1f}" '
            f'stroke="#{"38BDAE" if i == 0 else "24283B"}" stroke-width="{"1.2" if i == 0 else "1"}"/>'
            f'<text x="{plot_x - 8:.1f}" y="{gy + 3.5:.1f}" text-anchor="end" class="mono" font-size="10.5" fill="#38BDAE">{val}</text>'
        )

    bars = []
    for hr in range(24):
        cnt = hours[hr]
        bh = (cnt / y_max) * plot_h if y_max > 0 else 0.0
        if cnt > 0 and bh < 3.0:
            bh = 3.0
        bx = plot_x + hr * slot_w + (slot_w - bar_w) / 2.0
        by = plot_y + plot_h - bh
        fill = "#38BDAE" if (cnt > 0 and cnt == peak_val) else "#BF91F3"
        if cnt > 0:
            bars.append(
                f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" '
                f'rx="2.5" fill="{fill}" opacity="0.92"><title>{hr:02d}:00 — {cnt} commits</title></rect>'
            )

    x_labels = []
    for hr in (0, 6, 12, 18, 23):
        lx = plot_x + hr * slot_w + slot_w / 2.0
        x_labels.append(
            f'<line x1="{lx:.1f}" y1="{plot_y + plot_h:.1f}" x2="{lx:.1f}" y2="{plot_y + plot_h + 4:.1f}" stroke="#38BDAE" stroke-width="1"/>'
            f'<text x="{lx:.1f}" y="{plot_y + plot_h + 16:.1f}" text-anchor="middle" class="mono" font-size="10.5" fill="#38BDAE">{hr:02d}</text>'
        )

    subtitle = html.escape(f"{total_commits:,} commits · {repo_count} repos")
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 495 220" width="495" height="220" role="img" aria-label="Commits by Hour Asia/Manila">
  <style>
    .sans {{ font-family: "Segoe UI", ui-sans-serif, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
  </style>
  <rect x="1" y="1" width="493" height="218" rx="10" fill="#1A1B27" stroke="#292E42" stroke-width="1.5"/>

  <text x="24" y="34" class="sans" font-size="18" font-weight="700" fill="#70A5FD">Commits (Asia/Manila)</text>
  <text x="470" y="33" text-anchor="end" class="mono" font-size="11" fill="#38BDAE">{subtitle}</text>

  <!-- Y Axis & Grid -->
  <line x1="{plot_x:.1f}" y1="{plot_y:.1f}" x2="{plot_x:.1f}" y2="{plot_y + plot_h:.1f}" stroke="#38BDAE" stroke-width="1.2"/>
  {''.join(grid_lines)}

  <!-- Bars -->
  {''.join(bars)}

  <!-- X Axis Ticks -->
  {''.join(x_labels)}
  <text x="470" y="207" text-anchor="end" class="mono" font-size="10" fill="#7982A9">hour of day (UTC+08:00)</text>
</svg>
'''


def render_languages_svg(lang_map: dict[str, dict[str, str | int]], repo_count: int) -> str:
    """Render a 1006x130 Tokyo Night Top Languages SVG across all accessible repos."""
    ranked = sorted(
        ((name, int(info["size"]), str(info["color"])) for name, info in lang_map.items() if int(info["size"]) > 0),
        key=lambda x: -x[1],
    )
    total_bytes = sum(sz for _, sz, _ in ranked)
    top = ranked[:5]
    other_bytes = sum(sz for _, sz, _ in ranked[5:])
    if other_bytes > 0:
        top.append(("Other", other_bytes, "#6E7681"))

    bar_x = 24.0
    bar_y = 54.0
    bar_w = 958.0
    bar_h = 12.0

    segments = []
    legends = []
    if total_bytes > 0:
        cur_x = bar_x
        for i, (name, sz, color) in enumerate(top):
            pct = (sz / total_bytes) * 100.0
            seg_w = (bar_x + bar_w - cur_x) if i == len(top) - 1 else (sz / total_bytes) * bar_w
            segments.append(
                f'<rect x="{cur_x:.2f}" y="{bar_y:.1f}" width="{max(1.0, seg_w):.2f}" height="{bar_h:.1f}" fill="{html.escape(color)}">'
                f'<title>{html.escape(name)}: {pct:.1f}%</title></rect>'
            )
            cur_x += seg_w

            lx = 24 + i * 160
            legends.append(
                f'<circle cx="{lx + 6}" cy="96" r="5" fill="{html.escape(color)}"/>'
                f'<text x="{lx + 18}" y="100" class="sans" font-size="13" font-weight="600" fill="#C0CAF5">{html.escape(name)}</text>'
                f'<text x="{lx + 18}" y="116" class="mono" font-size="11" fill="#7982A9">{pct:.1f}%</text>'
            )
    else:
        segments.append(f'<rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" fill="#292E42"/>')

    subtitle = html.escape(f"{repo_count} repos · by code bytes")
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1006 134" width="1006" height="134" role="img" aria-label="Top Languages Across All Repositories">
  <defs>
    <clipPath id="langBarClip">
      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="6"/>
    </clipPath>
  </defs>
  <style>
    .sans {{ font-family: "Segoe UI", ui-sans-serif, -apple-system, BlinkMacSystemFont, Helvetica, Arial, sans-serif; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
  </style>
  <rect x="1" y="1" width="1004" height="132" rx="10" fill="#1A1B27" stroke="#292E42" stroke-width="1.5"/>
  <text x="24" y="34" class="sans" font-size="18" font-weight="700" fill="#70A5FD">Top Languages</text>
  <text x="982" y="33" text-anchor="end" class="mono" font-size="11" fill="#38BDAE">{subtitle}</text>
  <g clip-path="url(#langBarClip)">
    {''.join(segments)}
  </g>
  {''.join(legends)}
</svg>
'''


def strip_3d_pie(svg_path: pathlib.Path = CONTRIB_3D_SVG) -> bool:
    """Remove the public-only bottom-left language pie group from the 3D contribution SVG."""
    if not svg_path.exists():
        return False
    tree = ET.parse(svg_path)
    root = tree.getroot()
    removed = False
    for child in list(root):
        if child.tag.endswith("g") and child.get("transform", "").startswith("translate(40, 520)"):
            root.remove(child)
            removed = True
    if removed:
        tree.write(svg_path, encoding="utf-8", xml_declaration=True)
    return removed


def main() -> None:
    if "--strip-3d-pie" in sys.argv:
        changed = strip_3d_pie()
        print(f"strip_3d_pie: {'removed' if changed else 'not present'}")
        return

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        raise SystemExit("GITHUB_TOKEN environment variable is required.")
    username = os.environ.get("USER_NAME", "geebojj").strip()

    user, use_viewer = fetch_user_overview(token, username)
    print(f"Auth mode: {'viewer (PAT)' if use_viewer else 'user (GITHUB_TOKEN fallback)'}")

    owned_repos, owned_scoped = fetch_repositories(token, username, ["OWNER"], use_viewer)
    all_repos, all_scoped = fetch_repositories(
        token, username, ["OWNER", "COLLABORATOR", "ORGANIZATION_MEMBER"], use_viewer
    )
    if not all_repos and owned_repos:
        all_repos = owned_repos

    priv_count = sum(1 for r in owned_repos if r.get("isPrivate"))
    print(f"Owned repositories: {len(owned_repos)} ({len(owned_repos) - priv_count} public, {priv_count} private)")

    commits, streak = fetch_contribution_calendar(token, username, user["createdAt"], use_viewer)
    loc_add, loc_del, total_hours, total_langs, loc_partial = compute_loc_and_hours(
        token, all_repos, user["id"], username
    )
    if owned_scoped or all_scoped:
        print("::notice::Running with repo-scoped token (public fallback). Ensure PROFILE_TOKEN has All repositories access.")

    stats = {
        "uptime": format_uptime(user["createdAt"]),
        "commits": commits,
        "followers": user["followers"]["totalCount"],
        "repos": len(owned_repos),
        "contributed": len(all_repos),
        "stars": sum(r["stargazers"]["totalCount"] for r in owned_repos),
        "loc_add": loc_add,
        "loc_del": loc_del,
        "loc_net": loc_add - loc_del,
        "loc_partial": loc_partial,
    }

    for svg_path in NEOFETCH_SVGS:
        if svg_path.exists():
            update_neofetch_svg(svg_path, stats)

    STREAK_SVG.write_text(render_streak_svg(commits, streak), encoding="utf-8")
    if not loc_partial:
        PRODUCTIVE_SVG.write_text(render_productive_time_svg(total_hours, len(all_repos)), encoding="utf-8")
        LANGUAGES_SVG.write_text(render_languages_svg(total_langs, len(all_repos)), encoding="utf-8")

    print(f"Updated telemetry SVGs for {username}: {stats}, streak={streak}, total_hourly_commits={sum(total_hours)}")


if __name__ == "__main__":
    main()
