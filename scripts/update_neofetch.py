"""Update dark_mode.svg and light_mode.svg with live GitHub GraphQL/REST telemetry."""

from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import json
import os
import pathlib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

REST_API = "https://api.github.com"
GRAPHQL_URL = f"{REST_API}/graphql"
ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE_FILE = ROOT / "cache" / "loc_cache.json"
SVG_FILES = (ROOT / "dark_mode.svg", ROOT / "light_mode.svg")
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
    today = (now or dt.datetime.now(dt.timezone.utc)).date()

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


def fetch_total_contributions(token: str, username: str, created_iso: str, use_viewer: bool) -> int:
    """Sum contributionCalendar.totalContributions across every year since account creation."""
    start_year = int(created_iso[:4])
    current_year = dt.datetime.now(dt.timezone.utc).year
    root_field = "viewer" if use_viewer else "user(login: $login)"
    vars_decl = "$from: DateTime!, $to: DateTime!" if use_viewer else "$login: String!, $from: DateTime!, $to: DateTime!"
    query = f"""
    query({vars_decl}) {{
      {root_field} {{
        contributionsCollection(from: $from, to: $to) {{
          contributionCalendar {{ totalContributions }}
        }}
      }}
    }}"""
    total = 0
    for year in range(start_year, current_year + 1):
        variables = {"from": f"{year}-01-01T00:00:00Z", "to": f"{year}-12-31T23:59:59Z"}
        if not use_viewer:
            variables["login"] = username
        data = graphql(token, query, variables)
        owner_obj = data["viewer"] if use_viewer else data["user"]
        total += owner_obj["contributionsCollection"]["contributionCalendar"]["totalContributions"]
    return total


def fetch_repositories_rest(token: str, username: str, affiliations: list[str]) -> tuple[list[dict], bool]:
    """Paginate repositories via REST API (/user/repos for PAT, /users/{u}/repos for public)."""
    # Try authenticated /user/repos first so private repos are included when token is a PAT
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


def fetch_repo_loc_graphql(token: str, name_with_owner: str, user_id: str) -> tuple[int, int]:
    """Sum additions and deletions authored by user_id via GraphQL."""
    owner, repo = name_with_owner.split("/", 1)
    query = """
    query($owner: String!, $repo: String!, $cursor: String) {
      repository(owner: $owner, name: $repo) {
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, after: $cursor) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  author { user { id } }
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
    cursor = None
    while True:
        branch = graphql(token, query, {"owner": owner, "repo": repo, "cursor": cursor})["repository"]["defaultBranchRef"]
        if not branch:
            break
        history = branch["target"]["history"]
        for commit in history["nodes"]:
            author_user = (commit.get("author") or {}).get("user")
            if author_user and author_user.get("id") == user_id:
                additions += commit["additions"]
                deletions += commit["deletions"]
        if not history["pageInfo"]["hasNextPage"]:
            break
        cursor = history["pageInfo"]["endCursor"]
    return additions, deletions


def fetch_repo_loc_rest(name_with_owner: str, username: str, token: str | None = None) -> tuple[int, int]:
    """Fallback REST LOC counter across commits authored by username."""
    additions = 0
    deletions = 0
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
        if len(commits) < 100:
            break
        page += 1
    return additions, deletions


def repo_key(name: str) -> str:
    """Return a non-reversible SHA-256 key so private repo names never enter public cache files."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:16]


def display_label(name: str, is_private: bool | None) -> str:
    """Mask private repo names in public GitHub Actions logs."""
    return f"[private:{repo_key(name)[:8]}]" if is_private else name


def fetch_repo_loc(
    token: str | None, name_with_owner: str, user_id: str | None, username: str, label: str
) -> tuple[int, int] | None:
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
                return 0, 0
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


def compute_loc(token: str | None, repos: list[dict], user_id: str | None, username: str) -> tuple[int, int, bool]:
    """Compute cached total additions and deletions across accessible repositories."""
    cache = load_cache()
    # Scrub any legacy plaintext owner/repo keys from public cache
    legacy_keys = [k for k in cache if "/" in k]
    dirty = bool(legacy_keys)
    for k in legacy_keys:
        del cache[k]

    total_add = 0
    total_del = 0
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
        if cached and cached.get("stamp") == stamp and (commit_total > 0 or pushed_at):
            add, dele = cached["additions"], cached["deletions"]
        else:
            res = fetch_repo_loc(token, name, user_id, username, label)
            if res is None:
                partial = True
                continue
            add, dele = res
            if commit_total > 0 or pushed_at or (add == 0 and dele == 0):
                cache[key] = {"stamp": stamp, "additions": add, "deletions": dele}
                dirty = True
        print(f"LOC {label}: +{add:,} / -{dele:,}")
        total_add += add
        total_del += dele

    if dirty:
        save_cache(cache)
    return total_add, total_del, partial


def set_tspan(root: ET.Element, element_id: str, text: str) -> None:
    el = root.find(f".//*[@id='{element_id}']")
    if el is not None:
        el.text = text


def justify_dots(root: ET.Element, dots_id: str, value_id: str, value: str, max_chars: int) -> None:
    """Adjust dot-leader length so right-aligned values sit flush at the card margin."""
    set_tspan(root, value_id, value)
    dots_count = max(2, max_chars - len(value))
    set_tspan(root, dots_id, " " + ("." * dots_count) + " ")


def update_svg(path: pathlib.Path, stats: dict[str, str | int]) -> None:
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


def main() -> None:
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

    commits = fetch_total_contributions(token, username, user["createdAt"], use_viewer)
    loc_add, loc_del, loc_partial = compute_loc(token, all_repos, user["id"], username)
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

    for svg_path in SVG_FILES:
        if svg_path.exists():
            update_svg(svg_path, stats)
    print(f"Updated neofetch SVGs for {username}: {stats}")


if __name__ == "__main__":
    main()
