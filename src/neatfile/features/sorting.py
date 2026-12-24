"""Matches filenames with project folders."""

from __future__ import annotations

import re
from functools import cache
from typing import TYPE_CHECKING, NamedTuple

from nclutils import pp

from neatfile.constants import MATCHING_STOPWORDS
from neatfile.models import Folder, MatchResult, NameWords, Project
from neatfile.models.plan import FolderChoice
from neatfile.utils.strings import split_camel_case, strip_special_chars, strip_stopwords
from neatfile.utils.text import display_text

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import numpy as np

# Minimum weighted folder score for a folder to be offered as a destination. Static embeddings
# score true synonyms around 0.35 to 0.8 and unrelated words at or below 0.2.
MATCH_THRESHOLD = 0.30
# Individual tokens may match more loosely than the folder as a whole so partial matches contribute.
TOKEN_THRESHOLD_FACTOR = 0.9


class Term(NamedTuple):
    """A token prepared for matching."""

    token: str
    lemma: str
    original: str
    """The token as it appeared in the name, before any digit stripping."""


class FolderIndex(NamedTuple):
    """Folder terms laid out for batched scoring."""

    folders: tuple[Folder, ...]
    """Folders that expose at least one term, in scoring order."""
    terms: tuple[Term, ...]
    """Every folder's terms, concatenated so each folder occupies one contiguous block."""
    lemmas: np.ndarray
    """Lemma of each entry in `terms`."""
    matrix: np.ndarray
    """Unit embedding of each entry in `terms`, one row per term."""
    starts: np.ndarray
    """Offset into `terms` where each folder's block begins."""


class _FolderScores(NamedTuple):
    """How well one filename matches every folder of an index."""

    index: FolderIndex
    terms: np.ndarray
    """Score of each filename term, one row each, against every folder term."""
    matched: np.ndarray
    """Whether each filename term, one row each, matches a term of each folder."""
    folders: np.ndarray
    """Score of each folder."""


@cache
def _folder_index(folders: tuple[Folder, ...]) -> FolderIndex:
    """Prepare and embed every folder's terms once so each file is scored with one matrix product.

    Args:
        folders (tuple[Folder, ...]): Candidate folders. Folders with no terms are dropped.

    Returns:
        FolderIndex: The concatenated terms, their embeddings, and each folder's block offset.
    """
    # Imported lazily so commands that never sort do not load the embedding stack.
    import numpy as np  # noqa: PLC0415

    from neatfile.utils import nlp  # noqa: PLC0415

    kept: list[Folder] = []
    terms: list[Term] = []
    starts: list[int] = []
    for folder in folders:
        folder_terms = _process_tokens_with_digits(tuple(sorted(folder.terms)))
        if not folder_terms:
            continue
        kept.append(folder)
        starts.append(len(terms))
        terms.extend(folder_terms)

    return FolderIndex(
        folders=tuple(kept),
        terms=tuple(terms),
        lemmas=np.array([t.lemma for t in terms], dtype=str),
        matrix=nlp.embed([t.token for t in terms]),
        starts=np.array(starts, dtype=int),
    )


def _similarity_matrix(
    file_terms: tuple[Term, ...],
    folder_terms: tuple[Term, ...],
    folder_matrix: np.ndarray | None = None,
    folder_lemmas: np.ndarray | None = None,
) -> np.ndarray:
    """Score every filename term against every folder term in one matrix product.

    A shared lemma counts as an exact match and overrides the embedding score.

    Args:
        file_terms (tuple[Term, ...]): Terms from the filename.
        folder_terms (tuple[Term, ...]): Terms from the folders.
        folder_matrix (np.ndarray | None, optional): Precomputed unit embeddings of `folder_terms`. Embedded on demand when omitted.
        folder_lemmas (np.ndarray | None, optional): Precomputed lemmas of `folder_terms`. Built on demand when omitted.

    Returns:
        np.ndarray: Scores in the range 0.0 to 1.0, shaped (len(file_terms), len(folder_terms)).
    """
    import numpy as np  # noqa: PLC0415

    from neatfile.utils import nlp  # noqa: PLC0415

    if folder_matrix is None:
        folder_matrix = nlp.embed([t.token for t in folder_terms])
    if folder_lemmas is None:
        folder_lemmas = np.array([t.lemma for t in folder_terms], dtype=str)

    file_matrix = nlp.embed([t.token for t in file_terms])
    scores = np.clip(file_matrix @ folder_matrix.T, 0.0, 1.0)

    file_lemmas = np.array([t.lemma for t in file_terms], dtype=str)
    scores[file_lemmas[:, None] == folder_lemmas[None, :]] = 1.0
    return scores


def _calculate_folder_score(
    total_score: float | np.ndarray, match_count: int | np.ndarray, total_tokens: int
) -> np.ndarray:
    """Calculate a weighted score balancing match quality and coverage for folder matching.

    Combine average similarity score with coverage ratio to determine overall folder match score. Coverage is weighted less (10%) than average similarity (90%) to prevent longer filenames from being penalized too heavily. Accepts one folder's numbers or arrays holding every folder's numbers.

    Args:
        total_score (float | np.ndarray): Sum of individual token match similarity scores
        match_count (int | np.ndarray): Number of tokens that matched above threshold
        total_tokens (int): Total number of tokens being matched

    Returns:
        np.ndarray: Combined weighted score between 0.0 and 1.0, 0.0 where nothing matched
    """
    import numpy as np  # noqa: PLC0415

    total_score = np.asarray(total_score, dtype=float)
    match_count = np.asarray(match_count, dtype=float)
    matched = match_count > 0
    avg_similarity = np.divide(
        total_score, match_count, out=np.zeros_like(total_score), where=matched
    )
    coverage = np.divide(match_count, total_tokens, out=np.zeros_like(total_score), where=matched)

    # Balance between quality of matches and quantity of matches, favoring quality
    return np.where(matched, avg_similarity * (0.9 + 0.1 * coverage), 0.0)


@cache
def _process_tokens_with_digits(tokens: tuple[str, ...]) -> tuple[Term, ...]:
    """Lemmatize tokens and add digit-stripped variants for tokens containing digits.

    Tokens that differ only by a number (`invoice2024` vs `invoice`) should still match, so each token with digits also contributes a stripped copy. Cached because the same folder terms are matched against every file sorted.

    Args:
        tokens (tuple[str, ...]): Tokens to process

    Returns:
        tuple[Term, ...]: Prepared terms, with stripped variants following their source token
    """
    from neatfile.utils import nlp  # noqa: PLC0415

    terms = []

    for token in tokens:
        terms.append(Term(token, nlp.lemmatize(token), token))

        if any(c.isdigit() for c in token):
            stripped_token = re.sub(r"\d+", "", token)
            if stripped_token:
                terms.append(Term(stripped_token, nlp.lemmatize(stripped_token), token))

    return tuple(terms)


def _score_folders(
    filename_tokens: list[str], folders: Sequence[Folder], *, threshold: float
) -> _FolderScores | None:
    """Score every folder against a filename, or return None when there is nothing to compare.

    Score every filename term against every folder term in one matrix product, keep each filename term's best folder term when it clears the token threshold, and weight each folder by match quality and coverage.
    """
    import numpy as np  # noqa: PLC0415

    if not any(folder.terms for folder in folders):
        return None

    index = _folder_index(tuple(folders))
    filename_terms = _process_tokens_with_digits(tuple(filename_tokens))
    pp.trace(f"SORT: filename_lemmas={[term.lemma for term in filename_terms]}")
    if not index.folders or not filename_terms:
        return None

    scores = _similarity_matrix(filename_terms, index.terms, index.matrix, index.lemmas)
    # Best folder term for each filename term, one column per folder
    best = np.maximum.reduceat(scores, index.starts, axis=1)
    matched = best > threshold * TOKEN_THRESHOLD_FACTOR
    folder_scores = _calculate_folder_score(
        np.where(matched, best, 0.0).sum(axis=0), matched.sum(axis=0), len(filename_tokens)
    )
    return _FolderScores(index=index, terms=scores, matched=matched, folders=folder_scores)


def _find_matching_folders(
    filename_tokens: list[str], folders: Sequence[Folder], threshold: float = MATCH_THRESHOLD
) -> list[MatchResult]:
    """Compare filename tokens against folder names using semantic similarity to find matching folders.

    Return folders that exceed the similarity threshold, sorted by match quality.

    Args:
        filename_tokens (list[str]): Tokens extracted from the filename to match against folders
        folders (Sequence[Folder]): Folders to evaluate for matches, with ignored folders already left out
        threshold (float, optional): Minimum semantic similarity score required for a match. Defaults to MATCH_THRESHOLD.

    Returns:
        list[MatchResult]: Matching folders sorted by similarity score
    """
    import numpy as np  # noqa: PLC0415

    scored = _score_folders(filename_tokens, folders, threshold=threshold)
    if scored is None:
        return []

    index, scores, matched, folder_scores = scored
    block_ends = np.append(index.starts[1:], len(index.terms))
    matches = []
    for folder_pos in np.flatnonzero(folder_scores >= threshold):
        folder = index.folders[folder_pos]
        block = slice(index.starts[folder_pos], block_ends[folder_pos])
        # argmax picks the first of equal scores, so earlier folder terms win ties
        best_terms = scores[:, block].argmax(axis=1) + block.start
        matched_terms = {
            index.terms[term_pos].original for term_pos in best_terms[matched[:, folder_pos]]
        }
        folder_score = float(folder_scores[folder_pos])
        pp.trace(
            display_text(
                f"SORT: {folder.path} matched with score {folder_score} and terms {matched_terms}"
            )
        )
        matches.append(MatchResult(folder, folder_score, matched_terms))

    matches.sort(key=lambda x: x.score, reverse=True)
    return matches


def _match_by_jd_number(terms: tuple[str, ...], project: Project) -> Folder | None:
    """Find a matching folder by looking for Johnny Decimal numbers in the provided terms.

    Search through the terms for strings matching JD number patterns (e.g. '12-34', '12.34', or '12'). If a match is found, return the first folder with a matching JD number.

    Args:
        terms (tuple[str, ...]): Terms to search for JD numbers
        project (Project): The project whose folders are searched

    Returns:
        Folder | None: The matching folder if found, None otherwise
    """
    # Only Johnny Decimal folders have a number, so other projects never match
    for term in terms:
        for folder in project.matchable_folders:
            if folder.number == term:
                return folder

    return None


@cache
def _folder_lemmas(folders: tuple[Folder, ...]) -> frozenset[str]:
    """Return the lemma of every folder term, to find the filename words that name a folder."""
    return frozenset(
        term.lemma
        for folder in folders
        for term in _process_tokens_with_digits(tuple(sorted(folder.terms)))
    )


def _join_folder_names(tokens: list[str], *, folder_lemmas: frozenset[str]) -> list[str]:
    """Join neighboring words that a folder writes as one, so `tax returns` finds `TaxReturns`.

    Prefer the longest run of words. Leave digits apart, because the parts of a date would join
    into another number.
    """
    from neatfile.utils import nlp  # noqa: PLC0415

    # A word can be longer than its lemma by an ending such as "ing"
    max_length = max(map(len, folder_lemmas), default=0) + 3
    joined: list[str] = []
    start = 0
    while start < len(tokens):
        name = tokens[start]
        end = start + 1
        candidate = name
        for position in range(start + 1, len(tokens)):
            candidate += tokens[position]
            if len(candidate) > max_length:
                break
            if not candidate.isdigit() and nlp.lemmatize(candidate) in folder_lemmas:
                name = candidate
                end = position + 1
        joined.append(name)
        start = end
    return joined


def _keep_folder_names_whole(
    split: list[str], *, whole: list[str], folder_lemmas: frozenset[str]
) -> list[str]:
    """Return the split words, but with each joined word that a folder is named for left whole.

    The parts of such a word would match other folders as well as the word matches its own, so
    `MyTaxes` would tie between the folders `MyTaxes` and `Taxes`.
    """
    kept: list[str] = [*split]
    for word in whole:
        if word in split:
            continue
        lemmas = {term.lemma for term in _process_tokens_with_digits((word,))}
        if lemmas.isdisjoint(folder_lemmas):
            continue
        for part in split_camel_case(string_list=[word]):
            # Cleaning leaves out the parts that are filler words
            if part in kept:
                kept.remove(part)
        kept.append(word)
    return kept


def _token_lists_to_match(
    words: NameWords, *, folders: tuple[Folder, ...], user_terms: tuple[str, ...]
) -> list[list[str]]:
    """Return the ways to read a name, each with the extra terms, that say what a file is about.

    Joined words are read whole as well as split, because a name such as `YouTube` loses its meaning
    in parts. Words that a folder writes as one are joined in both readings.
    """
    folder_lemmas = _folder_lemmas(folders)
    whole = _join_folder_names([*words.whole], folder_lemmas=folder_lemmas)
    split = _keep_folder_names_whole(
        _join_folder_names([*words.split], folder_lemmas=folder_lemmas),
        whole=whole,
        folder_lemmas=folder_lemmas,
    )
    terms = strip_stopwords(strip_special_chars([*user_terms]), stopwords=MATCHING_STOPWORDS)
    whole = strip_stopwords(whole, stopwords=MATCHING_STOPWORDS)
    split = strip_stopwords(split, stopwords=MATCHING_STOPWORDS)
    token_lists = [[*whole, *terms]]
    # Without words of its own, the split reading would score the extra terms alone as a perfect match
    if split and split != whole:
        token_lists.append([*split, *terms])
    return token_lists


def _rank_folders(
    words: NameWords, *, project: Project, user_terms: tuple[str, ...]
) -> list[MatchResult]:
    """Rank the project folders that match a file, best first.

    First attempt to match by Johnny Decimal number if using a JD project, which gives one match with a perfect score. Then find matching folders based on semantic similarity between tokens, and keep the best score that any reading of the name gives a folder.

    Args:
        words (NameWords): The words of the filename.
        project (Project): The project whose folders are candidates.
        user_terms (tuple[str, ...]): Extra terms to match alongside the filename.

    Returns:
        list[MatchResult]: Matching folders, best score first. Empty when no folder matches.
    """
    if jd_match := _match_by_jd_number(terms=user_terms, project=project):
        pp.trace(display_text(f"SORT: {words.whole} matched by jd number: {jd_match.path}"))
        return [MatchResult(jd_match, 1.0, {jd_match.number or ""})]

    best: dict[Path, MatchResult] = {}
    for tokens in _token_lists_to_match(
        words, folders=project.matchable_folders, user_terms=user_terms
    ):
        pp.trace(display_text(f"SORT: tokens to match: {tokens}"))
        for match in _find_matching_folders(
            filename_tokens=tokens, folders=project.matchable_folders
        ):
            known = best.get(match.folder.path)
            if known is None or match.score > known.score:
                best[match.folder.path] = match
    return sorted(best.values(), key=lambda match: match.score, reverse=True)


def needs_model(*, project: Project, user_terms: tuple[str, ...]) -> bool:
    """Report whether matching files to a project compares words, which needs the similarity model.

    Args:
        project (Project): The project whose folders are candidates.
        user_terms (tuple[str, ...]): Extra terms to match alongside the filename.

    Returns:
        bool: True unless a term names a folder outright, or no folder has words to compare.
    """
    if _match_by_jd_number(terms=user_terms, project=project):
        return False
    return any(folder.terms for folder in project.matchable_folders)


def prepare_model(*, project: Project, user_terms: tuple[str, ...]) -> None:
    """Download the similarity model if matching needs it and it is missing.

    Call this before matching the first file, so a download that fails or takes long comes before
    any other work.

    Args:
        project (Project): The project whose folders are candidates.
        user_terms (tuple[str, ...]): Extra terms to match alongside the filename.

    Raises:
        cappa.Exit: If the model cannot be downloaded.
    """
    if not needs_model(project=project, user_terms=user_terms):
        return

    from neatfile.utils.model_download import ensure_model  # noqa: PLC0415

    ensure_model()


def match_folders(
    words: NameWords, *, project: Project, user_terms: tuple[str, ...]
) -> tuple[FolderChoice, ...]:
    """List every project folder that matches a file, so a caller can plan or review the choice without prompting.

    Args:
        words (NameWords): The words of the filename.
        project (Project): The project whose folders are candidates.
        user_terms (tuple[str, ...]): Extra terms to match alongside the filename.

    Returns:
        tuple[FolderChoice, ...]: Matching folders with resolved paths, best score first. Empty when no folder matches.
    """
    return tuple(
        FolderChoice(
            path=match.folder.resolved_path,
            score=match.score,
            matched_terms=tuple(sorted(match.matched_terms)),
        )
        for match in _rank_folders(words, project=project, user_terms=user_terms)
    )


def folders_matching_name(words: NameWords, *, project: Project) -> frozenset[Path]:
    """Find the project folders that a filename matches without extra terms.

    Use this in place of `match_folders` when only the folders matter. It leaves out the work of
    describing each match, which adds up over the files of a large run.

    Args:
        words (NameWords): The words of the filename.
        project (Project): The project whose folders are candidates.

    Returns:
        frozenset[Path]: The resolved paths of the matching folders.
    """
    matching: set[Path] = set()
    for tokens in _token_lists_to_match(words, folders=project.matchable_folders, user_terms=()):
        scored = _score_folders(tokens, project.matchable_folders, threshold=MATCH_THRESHOLD)
        if scored is not None:
            matching.update(
                folder.resolved_path
                for folder, score in zip(scored.index.folders, scored.folders, strict=True)
                if score >= MATCH_THRESHOLD
            )
    return frozenset(matching)
