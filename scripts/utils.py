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
# an annotation with one of these words names a version: "(Sped Up)", " - Gravagerz Version"
RECORDING_WORDS = set(
    "remix instrumental inst live sped speed slowed nightcore acoustic acoustique demo orchestral cover karaoke reprise stripped "
    "unplugged session sessions lofi rework vip dub parody hardstyle techno piano reverb looped cinematic bit epic".split()
)
# same recording with another length, a different song only if the durations differ too
LENGTH_WORDS = set("edit extended radio single club".split())
GENERIC_WORDS = set("version mix ver".split())
# they do not tell two versions apart: "Original Version", "Album Version"
NEUTRAL_WORDS = set(
    "original album stereo mono explicit clean official audio remaster remastered bonus track "
    "the a an of and x vs by in at from up down to s".split()
)

# ANSI codes for the terminal
RED = "\033[91m"
YELLOW = "\033[93m"
UNDERLINED = "\033[4m"
RESET = "\033[0m"
# back to the start of the line and erase it, for the search counter
CLEAR_LINE = "\r\033[K"

PLATFORM_NAMES = {"spotify": "Spotify", "ytmusic": "YTMusic"}


class Track(TypedDict):
    id: str
    title: str  # original
    artists: list[str]
    album: str | None
    duration_ms: int | None
    added_at: str | None  # Spotify only
    cover: str | None  # image URL


class LibraryTrack(Track):
    playable: bool  # False once the platform withdrew the song
    # Spotify id or YTMusic feedback token, None if the song cannot be removed alone (it comes from an album saved on YTMusic)
    remove_ref: str | None


class Version(NamedTuple):
    recording: frozenset[str]  # {"diplo", "remix"}, empty for the original
    length: frozenset[str]  # {"extended"}


class NormalizedTrack(NamedTuple):
    title: str
    artists: tuple[str, ...]
    duration_ms: int | None
    version: Version


class Comparison(TypedDict):
    title_score: float
    artists_score: float
    duration_diff_ms: int | None
    rejected_by: list[str]  # duration, version, number, title, artists, not_addable, refused (by the user)


# a track of the target platform with its add_ref: Spotify id or YTMusic feedback token, None if it cannot be added
SearchResult = tuple[Track, str | None]


class Candidate(TypedDict):
    track: Track
    add_ref: str | None  # see SearchResult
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


def annotations(title):
    # what follows the title in parenthesis, brackets or after " - ", except the featured artists and the origin
    title = re.sub(r"\b(lo|low)[ -]fi\b", "lofi", title.lower())
    parts = [part.strip() for part in re.split(r"[()\[\]]| - ", title)[1:]]
    return {part for part in parts if part and not re.match(r"(feat|ft|featuring|with|avec|from)\b", part)}


def annotation_words(annotation):
    return set(re.findall(r"[^\W\d_]+", annotation))


def names_version(words):
    return bool(words & (RECORDING_WORDS | LENGTH_WORDS | GENERIC_WORDS))


def find_version(title) -> Version:
    recording = set()
    length = set()
    for words in map(annotation_words, annotations(title)):
        if names_version(words):
            length |= words & LENGTH_WORDS
            # the other words name the version: "gravagerz", "diplo", "english"
            recording |= words - LENGTH_WORDS - GENERIC_WORDS - NEUTRAL_WORDS
    return Version(frozenset(recording), frozenset(length))


def unknown_annotations(title):
    # "(A Colors Show)" can be another version or only a subtitle
    unknown = set()
    for annotation in annotations(title):
        words = annotation_words(annotation)
        if (words - NEUTRAL_WORDS) and not names_version(words):
            unknown.add(annotation)
    return unknown


def normalize_track(track: Track) -> NormalizedTrack:
    title = clean_name(remove_parentesis(remove_suffix(track["title"])).lower())
    artists = tuple(clean_name(artist.lower()) for artist in track["artists"])
    return NormalizedTrack(title, artists, track.get("duration_ms"), find_version(track["title"]))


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
    other_length = not close_durations(track_a.duration_ms, track_b.duration_ms)
    if other_length:
        rejected_by.append("duration")

    # a remix, a live or a sped up is a different track, the title can also have the keyword out of an annotation
    if (
        (track_a.version.recording != track_b.version.recording)
        or (other_length and (track_a.version.length != track_b.version.length))
        or (set(VERSION_KEYWORDS.findall(track_a.title)) != set(VERSION_KEYWORDS.findall(track_b.title)))
    ):
        rejected_by.append("version")

    if not exact:
        # "part 1" against "part 2"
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


def rank_candidates(track: Track, results: list[SearchResult]) -> list[Candidate]:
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


def has_match(candidates: list[Candidate]) -> bool:
    # the accepted ones come first
    return bool(candidates) and not candidates[0]["comparison"]["rejected_by"]


def is_sure(source, candidate):
    comparison = candidate["comparison"]
    duration_diff = comparison["duration_diff_ms"]
    # plans written before the choices were remembered have no "chosen"
    return candidate.get("chosen", False) or (
        (not comparison["rejected_by"])
        and (min(comparison["title_score"], comparison["artists_score"]) == 100)
        and (duration_diff is not None) and (abs(duration_diff) <= SURE_DURATION_MS)
        and (find_version(source["title"]) == find_version(candidate["track"]["title"]))
        and (unknown_annotations(source["title"]) == unknown_annotations(candidate["track"]["title"]))
    )


def add_duration(durations_by_key, track):
    # a key can hold several durations, e.g. a single and its extended mix
    durations_by_key.setdefault((track.title, track.artists, track.version), []).append(track.duration_ms)


def has_exact_match(track, durations_by_key):
    durations = durations_by_key.get((track.title, track.artists, track.version), [])
    return any(close_durations(track.duration_ms, duration) for duration in durations)


def build_track_index(tracks):
    normalized = [normalize_track(track) for track in tracks]
    titles = [track.title for track in normalized]
    durations_by_key = {}
    for track in normalized:
        add_duration(durations_by_key, track)
    return normalized, titles, durations_by_key


def close_titles(track, titles, threshold=TITLE_THRESHOLD):
    # same_track requires the title score, so it doubles as a prefilter computed in C
    hits = process.extract(
        track.title, titles, scorer=fuzz.token_sort_ratio, processor=default_process,
        score_cutoff=threshold, limit=None,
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
    seen: dict[tuple[str, tuple[str, ...], Version], list[int | None]] = {}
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
