#!/usr/bin/env python3
"""Build the bundled BAHomeTV channel playlist from public M3U sources.

Usage:

    python3 tools/build_playlist.py \
        --output app/src/main/assets/channels.json \
        --preserve app/src/main/assets/channels.json

The script fetches the five upstream playlists, normalizes CCTV/satellite
channels, keeps Guovin's province channels as local channels, interleaves up to
five sources per channel across providers, and writes a schemaVersion=1
playlist.  Channel numbers are preserved by id from --preserve so weekly
regeneration does not renumber existing channels.  When the channel data is
unchanged the output file is not rewritten, which keeps automated refresh
commits empty.

By default, fetch() only uses the primary upstream URLs; a source that cannot
be fetched is skipped.  Pass --allow-mirrors to also try public read-only
GitHub mirrors of raw.githubusercontent.com when generating locally on a
network where the primary endpoints are blocked.  Automated refreshes (for
example a GitHub Actions workflow for the public channels repo) should run
without --allow-mirrors.

Pass --strict-sources to abort with a non-zero exit status when any upstream
source cannot be fetched or parsed; in that case no playlist is written, so a
partial outage cannot replace a complete snapshot.

Only Python 3.9 and the standard library are required.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

USER_AGENT = "BAHomeTV-ChannelBuilder/0.0.1"
REQUEST_TIMEOUT = 15
MAX_SOURCES = 5
MIN_CHANNELS = 300
MIN_CCTV = 18
MIN_SATELLITE = 30
MIN_LOCAL = 200
MIN_NUMBER = 1
MAX_NUMBER = 999
FIRST_LOCAL_NUMBER = 201
REFERER_HEADER = "Referer"

GROUP_CCTV = "央视"
GROUP_SATELLITE = "卫视"
GROUP_LOCAL = "地方台"

SOURCES = (
    ("guovin", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.m3u"),
    ("fanmingming", "https://raw.githubusercontent.com/fanmingming/live/main/tv/m3u/index.m3u"),
    ("vbskycn", "https://raw.githubusercontent.com/vbskycn/iptv/master/tv/iptv4.m3u"),
    ("aptv", "https://raw.githubusercontent.com/Kimentanm/aptv/master/m3u/iptv.m3u"),
    ("iptv-org", "https://iptv-org.github.io/iptv/countries/cn.m3u"),
)

# CCTV-1..17 use their channel number, CCTV-5+ is number 18.
CCTV_NAMES = {
    1: "综合",
    2: "财经",
    3: "综艺",
    4: "中文国际",
    5: "体育",
    6: "电影",
    7: "国防军事",
    8: "电视剧",
    9: "纪录",
    10: "科教",
    11: "戏曲",
    12: "社会与法",
    13: "新闻",
    14: "少儿",
    15: "音乐",
    16: "奥林匹克",
    17: "农业农村",
}
CCTV_PLUS_NUMBER = 18
CCTV_PLUS_NAME = "CCTV-5+ 体育赛事"
CCTV_PLUS_ID = "cctv-5plus"

# Fixed satellite order; numbers start at 101 and missing entries keep their gap.
SATELLITE_CHANNELS = (
    ("sat-hunan", "湖南卫视"),
    ("sat-zhejiang", "浙江卫视"),
    ("sat-jiangsu", "江苏卫视"),
    ("sat-dongfang", "东方卫视"),
    ("sat-beijing", "北京卫视"),
    ("sat-anhui", "安徽卫视"),
    ("sat-shandong", "山东卫视"),
    ("sat-guangdong", "广东卫视"),
    ("sat-shenzhen", "深圳卫视"),
    ("sat-tianjin", "天津卫视"),
    ("sat-hebei", "河北卫视"),
    ("sat-shanxi", "山西卫视"),
    ("sat-neimenggu", "内蒙古卫视"),
    ("sat-liaoning", "辽宁卫视"),
    ("sat-jilin", "吉林卫视"),
    ("sat-heilongjiang", "黑龙江卫视"),
    ("sat-henan", "河南卫视"),
    ("sat-hubei", "湖北卫视"),
    ("sat-jiangxi", "江西卫视"),
    ("sat-dongnan", "东南卫视"),
    ("sat-guangxi", "广西卫视"),
    ("sat-hainan", "海南卫视"),
    ("sat-chongqing", "重庆卫视"),
    ("sat-sichuan", "四川卫视"),
    ("sat-guizhou", "贵州卫视"),
    ("sat-yunnan", "云南卫视"),
    ("sat-xizang", "西藏卫视"),
    ("sat-shaanxi", "陕西卫视"),
    ("sat-gansu", "甘肃卫视"),
    ("sat-qinghai", "青海卫视"),
    ("sat-ningxia", "宁夏卫视"),
    ("sat-xinjiang", "新疆卫视"),
    ("sat-sansha", "三沙卫视"),
    ("sat-dawanqu", "大湾区卫视"),
    ("sat-xianggang", "香港卫视"),
)
FIRST_SATELLITE_NUMBER = 101
SATELLITE_BY_NAME = {
    name: (FIRST_SATELLITE_NUMBER + index, channel_id)
    for index, (channel_id, name) in enumerate(SATELLITE_CHANNELS)
}

# Only these province groups from Guovin are treated as local channels.
LOCAL_REGIONS = frozenset(
    (
        "北京", "天津", "上海", "重庆",
        "河北", "山西", "内蒙古", "辽宁", "吉林", "黑龙江",
        "江苏", "浙江", "安徽", "福建", "江西", "山东", "河南",
        "湖北", "湖南", "广东", "广西", "海南",
        "四川", "贵州", "云南", "西藏", "陕西", "甘肃", "青海",
        "宁夏", "新疆",
    )
)

_ATTRIBUTE_PATTERN = re.compile(r'([\w-]+)="([^"]*)"')
_CCTV_PLUS_PATTERN = re.compile(r"^CCTV[\s\-]?5\s*[\+＋]", re.IGNORECASE)
_CCTV_PATTERN = re.compile(r"^CCTV[\s\-]?(\d{1,2})(?!\d)", re.IGNORECASE)
_BRACKET_PATTERN = re.compile(
    r"\s*[\(\[（【]\s*"
    r"(?:HD|UHD|FHD|SD|4K|8K|高清|超清|标清|蓝光|流畅|"
    r"\d{3,4}[piPI]|not\s*24/7|geo-blocked)"
    r"[^\)\]）】]*[\)\]）】]\s*",
    re.IGNORECASE,
)
_QUALITY_SUFFIX_PATTERN = re.compile(
    r"(?i)\s*(?:HD|UHD|FHD|SD|4K|8K|高清|超清|标清|蓝光|流畅)$"
)
_LOCAL_EMOJI_PATTERN = re.compile(r"^[^一-鿿]+")

_EXTINF_PREFIX = "#EXTINF"
_EXTVLCOPT_PREFIX = "#extvlcopt:"


# ---------------------------------------------------------------------------
# Fetching


def _mirror_urls(url):
    """Return public mirrors that serve the same GitHub raw file."""
    prefix = "https://raw.githubusercontent.com/"
    if not url.startswith(prefix):
        return []
    mirrors = ["https://ghproxy.net/" + url]
    parts = url[len(prefix):].split("/", 3)
    if len(parts) == 4 and all(parts):
        owner, repo, branch, path = parts
        mirrors.append(
            "https://jsd.onmicrosoft.cn/gh/{owner}/{repo}@{branch}/{path}".format(
                owner=owner, repo=repo, branch=branch, path=path
            )
        )
    return mirrors


def _read_url(url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read().decode("utf-8-sig", errors="replace")
    if "#EXTINF" not in text:
        raise ValueError("response is not an M3U playlist")
    return text


def fetch(url, timeout=REQUEST_TIMEOUT, retries=1, allow_mirrors=False):
    """Fetch a playlist, retrying once.

    Mirrors are only attempted when ``allow_mirrors`` is true so scheduled
    refreshes do not silently trust third-party proxies.
    """
    attempts = [(url, retries + 1)]
    if allow_mirrors:
        attempts.extend((mirror, 1) for mirror in _mirror_urls(url))

    errors = []
    for candidate, candidate_attempts in attempts:
        for attempt in range(candidate_attempts):
            try:
                text = _read_url(candidate, timeout)
                if candidate != url:
                    print(
                        "note: fetched via mirror {}".format(candidate),
                        file=sys.stderr,
                    )
                return text
            except Exception as exc:  # network, HTTP, decode and content errors
                errors.append("{}: {}".format(candidate, exc))
                if attempt + 1 < candidate_attempts:
                    time.sleep(1)
    raise RuntimeError("; ".join(errors))


# ---------------------------------------------------------------------------
# Parsing


def is_http_url(url):
    lowered = (url or "").strip().lower()
    return lowered.startswith("http://") or lowered.startswith("https://")


def _find_unquoted_comma(line):
    quoted = False
    for index, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif char == "," and not quoted:
            return index
    return -1


def _parse_extinf(line):
    separator = _find_unquoted_comma(line)
    header = line[:separator] if separator >= 0 else line
    title = line[separator + 1:].strip() if separator >= 0 else ""
    attributes = {
        key.lower(): value
        for key, value in _ATTRIBUTE_PATTERN.findall(header)
    }
    return {
        "attributes": attributes,
        "title": title,
        "ua": "",
        "referer": "",
    }


def _apply_vlc_option(option, pending):
    option = option.strip()
    separator = option.find("=")
    if separator <= 0:
        return
    key = option[:separator].strip().lower()
    value = option[separator + 1:].strip()
    if key == "http-user-agent":
        pending["ua"] = value
    elif key in ("http-referer", "http-referrer"):
        pending["referer"] = value


def _finalize_entry(pending, url):
    attributes = pending["attributes"]
    name = (
        pending["title"]
        or attributes.get("tvg-name", "").strip()
        or attributes.get("tvg-id", "").strip()
    )
    if not name:
        return None

    user_agent = pending["ua"] or attributes.get("http-user-agent", "").strip()
    referer = (
        pending["referer"]
        or attributes.get("http-referer", "").strip()
        or attributes.get("http-referrer", "").strip()
    )
    return {
        "name": name.strip(),
        "group": attributes.get("group-title", "").strip(),
        "url": url,
        "ua": user_agent,
        "headers": {REFERER_HEADER: referer} if referer else {},
    }


def parse_m3u(text):
    """Parse M3U text into entries with the same attributes as the app."""
    entries = []
    pending = None
    for raw_line in text.lstrip("\ufeff").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            if line.startswith(_EXTINF_PREFIX):
                pending = _parse_extinf(line)
            elif line.lower().startswith(_EXTVLCOPT_PREFIX) and pending is not None:
                _apply_vlc_option(line[len(_EXTVLCOPT_PREFIX):], pending)
            continue
        if pending is None:
            continue
        url = line.strip()
        if not is_http_url(url):
            # 非 http(s) 行直接过滤，保留 pending 以便同一频道仍有可用源。
            continue
        entry = _finalize_entry(pending, url)
        pending = None
        if entry is not None:
            entries.append(entry)
    return entries


# ---------------------------------------------------------------------------
# Normalization


def strip_quality_suffixes(name):
    """Drop quality markers such as HD, 4K, 高清 from CCTV/satellite names."""
    value = (name or "").strip()
    value = _BRACKET_PATTERN.sub(" ", value).strip()
    while True:
        stripped = _QUALITY_SUFFIX_PATTERN.sub("", value).strip()
        if stripped == value:
            return value
        value = stripped


def normalize_cctv_name(name):
    """Return the canonical CCTV name for an alias, or None."""
    value = strip_quality_suffixes(name)
    if _CCTV_PLUS_PATTERN.match(value):
        return CCTV_PLUS_NAME
    match = _CCTV_PATTERN.match(value)
    if match is None:
        return None
    number = int(match.group(1))
    if number not in CCTV_NAMES:
        return None
    return "CCTV-{} {}".format(number, CCTV_NAMES[number])


def normalize_satellite_name(name):
    """Return the canonical satellite name, or None."""
    value = strip_quality_suffixes(name)
    if value in SATELLITE_BY_NAME:
        return value
    return None


def local_region(group_title):
    """Map a Guovin province group such as ``☘️浙江频道`` to ``浙江``."""
    value = (group_title or "").strip()
    if not value.endswith("频道"):
        return None
    region = value[: -len("频道")].strip()
    region = _LOCAL_EMOJI_PATTERN.sub("", region).strip()
    if region in LOCAL_REGIONS:
        return region
    return None


def canonical_channel(name, group_title=""):
    """Map a raw entry to its stable channel identity, or None to ignore it."""
    raw_name = (name or "").strip()
    if not raw_name:
        return None

    cctv_name = normalize_cctv_name(raw_name)
    if cctv_name is not None:
        if cctv_name == CCTV_PLUS_NAME:
            return {
                "id": CCTV_PLUS_ID,
                "name": CCTV_PLUS_NAME,
                "number": CCTV_PLUS_NUMBER,
                "group": GROUP_CCTV,
                "region": "",
            }
        number = int(_CCTV_PATTERN.match(strip_quality_suffixes(raw_name)).group(1))
        return {
            "id": "cctv-{}".format(number),
            "name": cctv_name,
            "number": number,
            "group": GROUP_CCTV,
            "region": "",
        }

    satellite_name = normalize_satellite_name(raw_name)
    if satellite_name is not None:
        number, channel_id = SATELLITE_BY_NAME[satellite_name]
        return {
            "id": channel_id,
            "name": satellite_name,
            "number": number,
            "group": GROUP_SATELLITE,
            "region": "",
        }

    region = local_region(group_title)
    if region is not None:
        return {
            "id": "local-{}-{}".format(region, raw_name),
            "name": raw_name,
            "group": GROUP_LOCAL,
            "region": region,
        }

    return None


# ---------------------------------------------------------------------------
# Merging and numbering


def merge_sources(groups, limit=MAX_SOURCES):
    """Round-robin sources across providers, deduping URLs and capping count.

    Each element of ``groups`` is one provider's source list in priority order.
    The first source of every provider is taken, then the second of every
    provider, and so on, so later providers still contribute to the top 5.
    """
    groups = [list(group) for group in groups]
    merged = []
    seen = set()
    depth = 0
    while len(merged) < limit:
        found_at_depth = False
        for group in groups:
            if depth >= len(group):
                continue
            found_at_depth = True
            item = group[depth]
            url = (item.get("url") or "").strip()
            if not is_http_url(url) or url in seen:
                continue
            headers = item.get("headers")
            merged.append(
                {
                    "url": url,
                    "ua": item.get("ua", ""),
                    "headers": dict(headers) if headers else {},
                }
            )
            seen.add(url)
            if len(merged) >= limit:
                return merged
        if not found_at_depth:
            break
        depth += 1
    return merged


def build_channels(sources_entries):
    """Build canonical channels from ``[(source_key, entries), ...]``."""
    channels = {}
    for source_key, entries in sources_entries:
        # Local channels are intentionally taken from Guovin province groups only.
        allow_local = source_key == "guovin"
        for entry in entries:
            canonical = canonical_channel(
                entry.get("name", ""),
                entry.get("group", "") if allow_local else "",
            )
            if canonical is None:
                continue

            channel = channels.get(canonical["id"])
            if channel is None:
                channel = {
                    "id": canonical["id"],
                    "name": canonical["name"],
                    "group": canonical["group"],
                    "region": canonical.get("region", ""),
                    "sources": [],
                    "_source_groups": {},
                }
                if "number" in canonical:
                    channel["number"] = canonical["number"]
                channels[canonical["id"]] = channel

            channel["_source_groups"].setdefault(source_key, []).append(
                {
                    "url": (entry.get("url") or "").strip(),
                    "ua": entry.get("ua", ""),
                    "headers": dict(entry.get("headers") or {}),
                }
            )

    for channel in channels.values():
        channel["sources"] = merge_sources(
            list(channel.pop("_source_groups").values())
        )
    return list(channels.values())


def assign_numbers(channels, preserved=None):
    """Assign unique numbers, keeping fixed CCTV/satellite numbers and old ids."""
    preserved = preserved or {}
    fixed = []
    local_channels = []
    for channel in channels:
        if channel.get("group") == GROUP_LOCAL:
            local_channels.append(channel)
        else:
            fixed.append(channel)

    used = set()
    numbered = []
    for channel in fixed:
        number = channel.get("number")
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or not MIN_NUMBER <= number <= MAX_NUMBER
            or number in used
        ):
            raise ValueError(
                "频道「{}」缺少合法的固定频道号".format(channel.get("name", ""))
            )
        used.add(number)
        numbered.append(dict(channel, number=number))

    # Preserve old local numbers by id before allocating new ones.
    local_by_id = {channel["id"]: channel for channel in local_channels}
    assigned = {}
    for channel_id, channel in local_by_id.items():
        number = preserved.get(channel_id)
        if (
            isinstance(number, int)
            and not isinstance(number, bool)
            and FIRST_LOCAL_NUMBER <= number <= MAX_NUMBER
            and number not in used
        ):
            assigned[channel_id] = number
            used.add(number)

    # Prefer channels with more sources when allocating new numbers.
    pending = sorted(
        (
            channel
            for channel_id, channel in local_by_id.items()
            if channel_id not in assigned
        ),
        key=lambda channel: (
            -len(channel.get("sources") or []),
            channel.get("name", ""),
            channel["id"],
        ),
    )
    next_number = FIRST_LOCAL_NUMBER
    for channel in pending:
        while next_number <= MAX_NUMBER and next_number in used:
            next_number += 1
        if next_number > MAX_NUMBER:
            break  # 超出 999 时按源数量/名称顺序截断剩余地方台
        assigned[channel["id"]] = next_number
        used.add(next_number)
        next_number += 1

    for channel_id, channel in local_by_id.items():
        number = assigned.get(channel_id)
        if number is not None:
            numbered.append(dict(channel, number=number))

    return sorted(numbered, key=lambda channel: (channel["number"], channel["id"]))


# ---------------------------------------------------------------------------
# Validation and output


def validate(channels, enforce_minimums=True):
    """Validate the generated playlist and return count statistics."""
    if not channels:
        raise ValueError("频道列表为空")

    ids = set()
    numbers = set()
    counts = {GROUP_CCTV: 0, GROUP_SATELLITE: 0, GROUP_LOCAL: 0}
    total_sources = 0

    for channel in channels:
        channel_id = (channel.get("id") or "").strip()
        name = (channel.get("name") or "").strip()
        group = (channel.get("group") or "").strip()
        if not channel_id:
            raise ValueError("存在 id 为空的频道")
        if not name:
            raise ValueError("存在名称为空的频道")
        if group not in counts:
            raise ValueError("频道「{}」分组不合法：{}".format(name, group))

        number = channel.get("number")
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or not MIN_NUMBER <= number <= MAX_NUMBER
        ):
            raise ValueError("频道「{}」频道号不合法：{}".format(name, number))
        if number in numbers:
            raise ValueError("频道号重复：{}（{}）".format(number, name))
        if channel_id in ids:
            raise ValueError("频道 id 重复：{}".format(channel_id))
        ids.add(channel_id)
        numbers.add(number)
        counts[group] += 1

        if group == GROUP_LOCAL and not (channel.get("region") or "").strip():
            raise ValueError("地方台「{}」缺少 region".format(name))

        sources = channel.get("sources") or []
        if not sources:
            raise ValueError("频道「{}」没有可用源".format(name))
        if len(sources) > MAX_SOURCES:
            raise ValueError("频道「{}」的源超过 {} 个".format(name, MAX_SOURCES))
        urls = set()
        for source in sources:
            url = (source.get("url") or "").strip()
            if not is_http_url(url):
                raise ValueError("频道「{}」包含非 http(s) 源：{}".format(name, url))
            if url in urls:
                raise ValueError("频道「{}」源重复：{}".format(name, url))
            urls.add(url)
            if not isinstance(source.get("ua", ""), str):
                raise ValueError("频道「{}」的 ua 不是字符串".format(name))
            if not isinstance(source.get("headers") or {}, dict):
                raise ValueError("频道「{}」的 headers 不是对象".format(name))
        total_sources += len(sources)

    if enforce_minimums:
        if len(channels) < MIN_CHANNELS:
            raise ValueError(
                "频道数量不足：{} < {}".format(len(channels), MIN_CHANNELS)
            )
        if counts[GROUP_CCTV] < MIN_CCTV:
            raise ValueError(
                "央视频道不足：{} < {}".format(counts[GROUP_CCTV], MIN_CCTV)
            )
        if counts[GROUP_SATELLITE] < MIN_SATELLITE:
            raise ValueError(
                "卫视频道不足：{} < {}".format(counts[GROUP_SATELLITE], MIN_SATELLITE)
            )
        if counts[GROUP_LOCAL] < MIN_LOCAL:
            raise ValueError(
                "地方台不足：{} < {}".format(counts[GROUP_LOCAL], MIN_LOCAL)
            )

    return {
        "channels": len(channels),
        "cctv": counts[GROUP_CCTV],
        "satellite": counts[GROUP_SATELLITE],
        "local": counts[GROUP_LOCAL],
        "sources": total_sources,
    }


def _utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ordered_source(source):
    headers = source.get("headers") or {}
    return {
        "url": source["url"],
        "ua": source.get("ua", ""),
        "headers": {key: headers[key] for key in headers},
    }


def _ordered_channel(channel):
    return {
        "id": channel["id"],
        "name": channel["name"],
        "number": channel["number"],
        "group": channel["group"],
        "region": channel.get("region", ""),
        "sources": [_ordered_source(source) for source in channel["sources"]],
    }


def make_playlist(channels, updated_at=None):
    return {
        "schemaVersion": 1,
        "updatedAt": updated_at or _utc_now(),
        "channels": [_ordered_channel(channel) for channel in channels],
    }


def load_preserved_numbers(path):
    """Read channel numbers by id from an existing playlist."""
    target = Path(path)
    if not target.exists():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(
            "warning: cannot read preserved playlist {}: {}".format(path, exc),
            file=sys.stderr,
        )
        return {}

    preserved = {}
    for channel in data.get("channels", []) if isinstance(data, dict) else []:
        if (
            isinstance(channel, dict)
            and isinstance(channel.get("id"), str)
            and isinstance(channel.get("number"), int)
            and not isinstance(channel.get("number"), bool)
        ):
            preserved[channel["id"]] = channel["number"]
    return preserved


def write_playlist(path, channels):
    """Write the playlist unless the channel data is unchanged."""
    target = Path(path)
    playlist = make_playlist(channels)

    if target.exists():
        try:
            existing = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = None
        if (
            isinstance(existing, dict)
            and existing.get("schemaVersion") == 1
            and existing.get("channels") == playlist["channels"]
        ):
            return False

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(
        json.dumps(playlist, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
        encoding="utf-8",
    )
    os.replace(str(temporary), str(target))
    return True


# ---------------------------------------------------------------------------
# CLI


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        default="app/src/main/assets/channels.json",
        help="playlist JSON to write",
    )
    parser.add_argument(
        "--preserve",
        default=None,
        help="existing playlist whose channel numbers are preserved by id",
    )
    parser.add_argument(
        "--allow-mirrors",
        action="store_true",
        help="fall back to public GitHub mirrors when a primary source fails; "
        "off by default so automated refreshes only trust the primary URLs",
    )
    parser.add_argument(
        "--strict-sources",
        action="store_true",
        help="fail with a non-zero exit status when any upstream source cannot "
        "be fetched or parsed; no playlist is written in that case",
    )
    args = parser.parse_args(argv)

    preserved_path = args.preserve
    if preserved_path is None and Path(args.output).exists():
        preserved_path = args.output
    preserved = (
        load_preserved_numbers(preserved_path) if preserved_path is not None else {}
    )

    sources_entries = []
    skipped = []
    for source_key, url in SOURCES:
        try:
            text = fetch(url, allow_mirrors=args.allow_mirrors)
            entries = parse_m3u(text)
            if not entries:
                raise ValueError("playlist contains no channel entries")
        except Exception as exc:
            skipped.append(source_key)
            print(
                "warning: source {} skipped: {}".format(source_key, exc),
                file=sys.stderr,
            )
            continue
        print("source {}: {} entries".format(source_key, len(entries)))
        sources_entries.append((source_key, entries))

    if args.strict_sources and skipped:
        print(
            "error: source(s) failed: {}; refusing to write a partial "
            "playlist".format(", ".join(skipped)),
            file=sys.stderr,
        )
        return 1

    channels = assign_numbers(build_channels(sources_entries), preserved)
    try:
        stats = validate(channels)
    except ValueError as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 1

    print(
        "channels={channels} cctv={cctv} satellite={satellite} "
        "local={local} sources={sources}".format(**stats)
    )
    if skipped:
        print("skipped sources: {}".format(", ".join(skipped)))

    if write_playlist(args.output, channels):
        print("wrote {}".format(args.output))
    else:
        print("unchanged; not rewriting {}".format(args.output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
