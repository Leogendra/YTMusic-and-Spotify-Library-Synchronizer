from rapidfuzz import fuzz, process
from rapidfuzz.utils import default_process
from datetime import datetime, timezone
from typing import NamedTuple, TypedDict
import json
import os
import re

VERSION_KEYWORDS = re.compile(r"\b(remix|instrumental|live)\b")
TITLE_THRESHOLD = 90
ARTISTS_THRESHOLD = 90
DURATION_TOLERANCE_MS = 3000
# same song at first sight: identical title and artists once normalized, durations within the rounding of YTMusic
SURE_DURATION_MS = 1000
# ignored by the matching, but a match where only one title has them needs a look
VARIANT_WORDS = re.compile(r"\b(version|mix|edit|extended|acoustic|demo|orchestral|slowed|sped|nightcore|cover|karaoke|reprise)\b")

# ANSI codes for the terminal
RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
UNDERLINED = "\033[4m"
RESET = "\033[0m"


class Track(TypedDict):
    id: str
    title: str  # original
    artists: list[str]
    album: str | None
    duration_ms: int | None
    added_at: str | None  # Spotify only
    cover: str | None  # image URL


class NormalizedTrack(NamedTuple):
    title: str
    artists: tuple[str, ...]
    duration_ms: int | None


class Comparison(TypedDict):
    title_score: float
    artists_score: float
    duration_diff_ms: int | None
    rejected_by: list[str]  # duration, version, number, title, artists, not_addable, refused (by the user)


class Candidate(TypedDict):
    track: Track
    add_ref: str | None  # Spotify id or YTMusic feedback token, None if it cannot be added
    album_score: float
    chosen: bool  # accepted by the user in an earlier review
    comparison: Comparison




def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path, data):
    # write then rename, an interrupted run never leaves a truncated file
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def read_json(path):
    with open(path, "r", encoding="utf-8") as file:
        return json.load(file)


def clean_name(name):
    # "jay-z" -> "jay z", not "jayz"
    name = name.replace("-", " ").replace(",", "").strip()
    return re.sub(r"\s+", " ", name)


def should_remove(content):
    return not VERSION_KEYWORDS.search(content.lower())


def remove_parentesis(name):
    # remove parenthesis and brackets if there is no keyword inside
    pattern = re.compile(r"[\(\[](.*?)[\)\]]")
    return pattern.sub(lambda m: "" if should_remove(m.group(1)) else m.group(0), name).strip()


def remove_suffix(name):
    # Spotify suffixes like " - Remastered 2011", kept if there is a keyword inside
    title, separator, suffix = name.partition(" - ")
    return title if (separator and should_remove(suffix)) else name


def search_title(name):
    # "(feat. X)" and annotations make the search miss, versions are kept
    return remove_parentesis(remove_suffix(name))


def normalize_track(track: Track) -> NormalizedTrack:
    title = clean_name(remove_parentesis(remove_suffix(track["title"])).lower())
    artists = tuple(clean_name(artist.lower()) for artist in track["artists"])
    return NormalizedTrack(title, artists, track.get("duration_ms"))


def close_durations(duration_a, duration_b):
    # an unknown duration cannot veto
    if (duration_a is None) or (duration_b is None):
        return True
    return abs(duration_a - duration_b) <= DURATION_TOLERANCE_MS


def compare_tracks(track_a: NormalizedTrack, track_b: NormalizedTrack) -> Comparison:
    """
    Single matching criterion shared by the diff and the search, inputs come from normalize_track
    """
    exact = (track_a.title, track_a.artists) == (track_b.title, track_b.artists)
    title_score = artists_score = 100.0
    rejected_by = []

    # the duration only vetoes, same artist and close duration is still often another song
    if not close_durations(track_a.duration_ms, track_b.duration_ms):
        rejected_by.append("duration")

    if not exact:
        # a remix or a live is a different track, so is "part 1" against "part 2"
        if set(VERSION_KEYWORDS.findall(track_a.title)) != set(VERSION_KEYWORDS.findall(track_b.title)):
            rejected_by.append("version")
        if set(re.findall(r"\d+", track_a.title)) != set(re.findall(r"\d+", track_b.title)):
            rejected_by.append("number")

        title_score = fuzz.token_sort_ratio(track_a.title, track_b.title, processor=default_process)
        # token_set_ratio tolerates featured artists missing on one side
        artists_score = fuzz.token_set_ratio(" ".join(track_a.artists), " ".join(track_b.artists), processor=default_process)
        if (title_score < TITLE_THRESHOLD):
            rejected_by.append("title")
        if (artists_score < ARTISTS_THRESHOLD):
            rejected_by.append("artists")

    known_durations = (track_a.duration_ms is not None) and (track_b.duration_ms is not None)
    return {
        "title_score": round(title_score, 1),
        "artists_score": round(artists_score, 1),
        "duration_diff_ms": track_b.duration_ms - track_a.duration_ms if known_durations else None,
        "rejected_by": rejected_by,
    }


def same_track(track_a: NormalizedTrack, track_b: NormalizedTrack) -> bool:
    return not compare_tracks(track_a, track_b)["rejected_by"]


def rank_candidates(track: Track, results: list[tuple[Track, str | None]]) -> list[Candidate]:
    """
    Returns the closest results, the accepted ones first, then the rejected ones with the reasons in rejected_by
    """
    normalized = normalize_track(track)
    album = track.get("album") or ""
    candidates = []

    for result, add_ref in results:
        comparison = compare_tracks(normalized, normalize_track(result))
        if (add_ref is None):
            comparison["rejected_by"].append("not_addable")
        album_score = round(fuzz.ratio(album, result.get("album") or "", processor=default_process), 1)
        candidates.append({"track": result, "add_ref": add_ref, "album_score": album_score, "chosen": False, "comparison": comparison})

    def closeness(candidate):
        comparison = candidate["comparison"]
        # closest title first, the album breaks ties between a single and its album release
        if not comparison["rejected_by"]:
            return (0, comparison["title_score"], candidate["album_score"])
        return (-len(comparison["rejected_by"]), comparison["title_score"] + comparison["artists_score"], candidate["album_score"])

    return sorted(candidates, key=closeness, reverse=True)


def variants(track):
    return set(VARIANT_WORDS.findall(track["title"].lower()))


def is_sure(source, candidate):
    comparison = candidate["comparison"]
    duration_diff = comparison["duration_diff_ms"]
    # plans written before the choices were remembered have no "chosen"
    return candidate.get("chosen", False) or (
        (not comparison["rejected_by"])
        and (min(comparison["title_score"], comparison["artists_score"]) == 100)
        and (duration_diff is not None) and (abs(duration_diff) <= SURE_DURATION_MS)
        and (variants(source) == variants(candidate["track"]))
    )


def add_duration(durations_by_key, track):
    # a key can hold several durations, e.g. a single and its extended mix
    durations_by_key.setdefault((track.title, track.artists), []).append(track.duration_ms)


def has_exact_match(track, durations_by_key):
    durations = durations_by_key.get((track.title, track.artists), [])
    return any(close_durations(track.duration_ms, duration) for duration in durations)


def build_track_index(tracks):
    normalized = [normalize_track(track) for track in tracks]
    titles = [track.title for track in normalized]
    durations_by_key = {}
    for track in normalized:
        add_duration(durations_by_key, track)
    return normalized, titles, durations_by_key


def close_titles(track, titles):
    # same_track requires the title score, so it doubles as a prefilter computed in C
    hits = process.extract(
        track.title, titles, scorer=fuzz.token_sort_ratio, processor=default_process,
        score_cutoff=TITLE_THRESHOLD, limit=None,
    )
    return [i for _, _, i in hits]


def is_track_in_index(track, index):
    normalized, titles, durations_by_key = index
    # an exact key with a distant duration is compared too, and same_track rejects it
    return has_exact_match(track, durations_by_key) or any(same_track(track, normalized[i]) for i in close_titles(track, titles))


def find_missing(
    source_tracks: list[Track], target_tracks: list[Track], accepted: dict[str, list[Track]], refused: dict[str, set[str]],
) -> tuple[list[Track], list[tuple[Track, list[Candidate]]]]:
    """
    Returns the source tracks missing from the target, and those present without being sure with their target tracks
    accepted gives the target tracks accepted by the user for a source id, any of them in the target is enough
    refused gives the target ids refused by the user for a source id, they do not count as present
    """
    missing = []
    doubtful = []
    seen: dict[tuple[str, tuple[str, ...]], list[int | None]] = {}
    target_index = build_track_index(target_tracks)
    normalized_targets, titles, _ = target_index

    for track in source_tracks:
        normalized = normalize_track(track)
        # "Overcompensate" and "Overcompensate (edit)" share a key, only a close duration is a duplicate
        if has_exact_match(normalized, seen):
            continue
        add_duration(seen, normalized)
        if any(is_track_in_index(normalize_track(match), target_index) for match in accepted.get(track["id"], [])):
            continue

        refused_ids = refused.get(track["id"], set())
        present = [
            target_tracks[i] for i in close_titles(normalized, titles)
            if same_track(normalized, normalized_targets[i]) and (target_tracks[i]["id"] not in refused_ids)
        ]
        # already in the library, so the add_ref is never used
        candidates = rank_candidates(track, [(match, match["id"]) for match in present])
        if not candidates:
            missing.append(track)
        elif not any(is_sure(track, candidate) for candidate in candidates):
            doubtful.append((track, candidates))

    return missing, doubtful
