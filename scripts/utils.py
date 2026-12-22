from rapidfuzz import fuzz, process
from rapidfuzz.utils import default_process
from datetime import datetime, timezone
from typing import NamedTuple, TypedDict
import json
import os
import re

# "version" alone is too broad, "Original Version" names the original, the duration tells versions apart
VERSION_KEYWORDS = re.compile(r"\b(remix|instrumental|live)\b")
TITLE_THRESHOLD = 90
ARTISTS_THRESHOLD = 90
# measured: the same master differs by 1 s at most, another master of the same song by 2.5 s,
# other versions by 4.6 s and more. Kept tight: a false match hides a track, a false missing one shows in the plan
DURATION_TOLERANCE_MS = 3000


# a TypedDict and not a dataclass: tracks go as-is into the JSON snapshots and plans and come back from read_json
# no platform field, the snapshot and the plan name it once at the top level
class Track(TypedDict):
    id: str
    title: str  # original, normalized only to compare
    artists: list[str]
    album: str | None
    duration_ms: int | None
    added_at: str | None  # ISO 8601, Spotify only


class NormalizedTrack(NamedTuple):
    title: str
    artists: tuple[str, ...]
    duration_ms: int | None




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


def create_folder(filePath):
    if not os.path.exists(filePath):
        os.makedirs(filePath)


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


def same_track(track_a: NormalizedTrack, track_b: NormalizedTrack) -> bool:
    """
    Single matching criterion shared by the diff and the search, inputs come from normalize_track
    """
    # the duration only vetoes, same artist and close duration is still often another song
    if not close_durations(track_a.duration_ms, track_b.duration_ms):
        return False
    if (track_a.title, track_a.artists) == (track_b.title, track_b.artists):
        return True

    # a remix or a live is a different track, so is "part 1" against "part 2"
    if set(VERSION_KEYWORDS.findall(track_a.title)) != set(VERSION_KEYWORDS.findall(track_b.title)):
        return False
    if set(re.findall(r"\d+", track_a.title)) != set(re.findall(r"\d+", track_b.title)):
        return False

    title_score = fuzz.token_sort_ratio(track_a.title, track_b.title, processor=default_process)
    # token_set_ratio tolerates featured artists missing on one side
    artists_score = fuzz.token_set_ratio(" ".join(track_a.artists), " ".join(track_b.artists), processor=default_process)
    return (title_score >= TITLE_THRESHOLD) and (artists_score >= ARTISTS_THRESHOLD)


def best_match(track: Track, results: list[tuple[Track, str]]) -> tuple[Track, str] | None:
    """
    Returns the (candidate, add_ref) pair closest to the track among those same_track accepts, None if none
    """
    normalized = normalize_track(track)
    album = track.get("album") or ""
    best, best_score = None, None

    for candidate, add_ref in results:
        normalized_candidate = normalize_track(candidate)
        if not same_track(normalized, normalized_candidate):
            continue
        # closest title first, the album breaks ties between a single and its album release
        score = (
            fuzz.token_sort_ratio(normalized.title, normalized_candidate.title, processor=default_process),
            fuzz.ratio(album, candidate.get("album") or "", processor=default_process),
        )
        if (best_score is None) or (score > best_score):
            best, best_score = (candidate, add_ref), score

    return best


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


def is_track_in_index(track, index):
    normalized, titles, durations_by_key = index
    if has_exact_match(track, durations_by_key):
        return True

    # same_track requires the title score, so it doubles as a prefilter computed in C
    # an exact key with a distant duration lands here too, and same_track rejects it
    hits = process.extract(
        track.title, titles, scorer=fuzz.token_sort_ratio, processor=default_process,
        score_cutoff=TITLE_THRESHOLD, limit=None,
    )
    return any(same_track(track, normalized[i]) for _, _, i in hits)


def find_missing(source_tracks: list[Track], target_tracks: list[Track]) -> list[Track]:
    """
    Returns the source tracks missing from the target, in source order
    """
    missing = []
    seen: dict[tuple[str, tuple[str, ...]], list[int | None]] = {}
    target_index = build_track_index(target_tracks)

    for track in source_tracks:
        normalized = normalize_track(track)
        # "Overcompensate" and "Overcompensate (edit)" share a key, only a close duration is a duplicate
        if not has_exact_match(normalized, seen):
            add_duration(seen, normalized)
            if not is_track_in_index(normalized, target_index):
                missing.append(track)

    return missing
