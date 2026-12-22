from rapidfuzz import fuzz, process
from rapidfuzz.utils import default_process
from datetime import datetime, timezone
import json
import os
import re

VERSION_KEYWORDS = re.compile(r"\b(remix|instrumental|version|live)\b")
TITLE_THRESHOLD = 90
ARTISTS_THRESHOLD = 90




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


def normalize_track(track):
    title = clean_name(remove_parentesis(remove_suffix(track["title"])).lower())
    artists = [clean_name(artist.lower()) for artist in track["artists"]]
    return title, artists


def same_track(title_a, artists_a, title_b, artists_b):
    """
    Single matching criterion shared by the diff and the search, inputs are normalized
    """
    if (title_a, artists_a) == (title_b, artists_b):
        return True

    # a remix or a live is a different track, so is "part 1" against "part 2"
    if set(VERSION_KEYWORDS.findall(title_a)) != set(VERSION_KEYWORDS.findall(title_b)):
        return False
    if set(re.findall(r"\d+", title_a)) != set(re.findall(r"\d+", title_b)):
        return False

    title_score = fuzz.token_sort_ratio(title_a, title_b, processor=default_process)
    # token_set_ratio tolerates featured artists missing on one side
    artists_score = fuzz.token_set_ratio(" ".join(artists_a), " ".join(artists_b), processor=default_process)
    return (title_score >= TITLE_THRESHOLD) and (artists_score >= ARTISTS_THRESHOLD)


def best_match(track, results):
    """
    Returns the (candidate, add_ref) pair closest to the track among those same_track accepts, None if none
    """
    title, artists = normalize_track(track)
    album = track.get("album") or ""
    best, best_score = None, None

    for candidate, add_ref in results:
        candidate_title, candidate_artists = normalize_track(candidate)
        if not same_track(title, artists, candidate_title, candidate_artists):
            continue
        # closest title first, the album breaks ties between a single and its album release
        score = (
            fuzz.token_sort_ratio(title, candidate_title, processor=default_process),
            fuzz.ratio(album, candidate.get("album") or "", processor=default_process),
        )
        if (best_score is None) or (score > best_score):
            best, best_score = (candidate, add_ref), score

    return best


def build_track_index(tracks):
    normalized = [normalize_track(track) for track in tracks]
    titles = [title for title, _ in normalized]
    keys = {(title, tuple(artists)) for title, artists in normalized}
    return normalized, titles, keys


def is_track_in_index(title, artists, index):
    normalized, titles, keys = index
    if (title, tuple(artists)) in keys:
        return True

    # same_track requires the title score, so it doubles as a prefilter computed in C
    hits = process.extract(
        title, titles, scorer=fuzz.token_sort_ratio, processor=default_process,
        score_cutoff=TITLE_THRESHOLD, limit=None,
    )
    return any(same_track(title, artists, *normalized[i]) for _, _, i in hits)


def find_missing(source_tracks, target_tracks):
    """
    Returns the source tracks missing from the target, in source order
    """
    missing = []
    seen = set()
    target_index = build_track_index(target_tracks)

    for track in source_tracks:
        title, artists = normalize_track(track)
        key = (title, tuple(artists))
        if (key not in seen):
            seen.add(key)
            if not is_track_in_index(title, artists, target_index):
                missing.append(track)

    return missing
