"""Repository releases."""

from __future__ import annotations

import json
import logging
import os
import sys
import warnings
from bisect import bisect
from datetime import datetime
from io import IOBase
from operator import attrgetter
from pathlib import Path
from typing import Any, Literal

from attrs import Factory, define, field

from lazyscribe._utils import utcnow
from lazyscribe.exception import VersionNotFoundError
from lazyscribe.repository import Repository

# Conditional import of the tomli library
if sys.version_info < (3, 11):
    import tomli
else:
    import tomllib as tomli

LOG = logging.getLogger(__name__)


@define(auto_attribs=True)
class ReleaseDiff:
    """Dataclass for holding the difference between two release objects.

    In particular, this class will be used to generate human-readable reports on the differences
    between two releases.

    Parameters
    ----------
    tags : tuple[str, str]
        Tags of the releases being compared.
    identical : list[str]
        The list of artifact-version combinations that are identical between the releases.
    modified : list[tuple[str, int, int]]
        A list of artifacts that exist in both releases, just with different versions.
        The second entry in each tuple is the version of the artifact present in the release
        corresponding to the first entry of ``tags``. The second entry in each tuple is the
        version corresponding to the second entry.
    unique : tuple[list[tuple[str, int]], list[tuple[str, int]]]
        A tuple of artifact-versions that exist only in the respective releases.
    """

    tags: tuple[str, str]
    identical: list[str]
    modified: list[tuple[str, int, int]]
    unique: tuple[list[tuple[str, int]], list[tuple[str, int]]]

    def report(self, repository: Repository) -> str:
        """Generate a human-readable report describing the differences between releases.

        Parameters
        ----------
        repository : lazyscribe.repository.Repository
            The repository that was used to generate the releases.

        Returns
        -------
        str
            A markdown-formatted string.
        """
        first_section_: str = f"# {self.tags[0]} vs. {self.tags[1]}\n\n"
        if self.identical:
            first_section_ += (
                f"The following artifacts are identical: {', '.join(self.identical)}\n"
            )
        if self.unique[0]:
            first_section_ += f"The following artifacts exist only in {self.tags[0]}: {', '.join(str(i) for i, _ in self.unique[0])}\n"
        if self.unique[1]:
            first_section_ += f"The following artifacts exist only in {self.tags[1]}: {', '.join(str(i) for i, _ in self.unique[1])}\n"
        binary_arts_: list[tuple[str, int, int]] = []
        art_diffs_: list[tuple[str, int, int, str]] = []
        for art, ref, other in self.modified:
            if repository._search_artifact_versions(art, ref).binary:
                binary_arts_.append((art, ref, other))
                continue
            if repository._search_artifact_versions(art, other).binary:
                binary_arts_.append((art, ref, other))
                continue
            art_diffs_.append(
                (art, ref, other, repository.get_version_diff(art, (ref, other)))
            )

        second_section_: str = ""
        if art_diffs_ or binary_arts_:
            second_section_ += (
                f"## Artifact comparison\n\nThis section contains artifacts that exist "
                f"in both {self.tags[0]} and {self.tags[1]} with different versions.\n"
            )
        if binary_arts_:
            # Find the maximum character length for each column
            artifact_name_length = max(
                [len("Artifact"), *(len(name) for name, _, _ in binary_arts_)]
            )
            ref_version_length = max(
                [len(self.tags[0]), *(len(str(ver)) for _, ver, _ in binary_arts_)]
            )
            other_version_length = max(
                [len(self.tags[1]), *(len(str(ver)) for _, _, ver in binary_arts_)]
            )

            def _tbl_line(x: str, y: str, z: str) -> str:
                return (
                    "| "
                    + " | ".join(
                        [
                            x.ljust(artifact_name_length),
                            y.ljust(ref_version_length),
                            z.ljust(other_version_length),
                        ]
                    )
                    + " |\n"
                )

            tbl_ = (
                _tbl_line("Artifact", self.tags[0], self.tags[1])
                + "| "
                + " | ".join(
                    [
                        "".join(["-"] * artifact_name_length),
                        "".join(["-"] * ref_version_length),
                        "".join(["-"] * other_version_length),
                    ]
                )
                + " |\n"
            )
            for art, ref, other in binary_arts_:
                tbl_ += _tbl_line(art, str(ref), str(other))

            second_section_ += f"The following artifacts are binary:\n\n{tbl_}\n\n"
        if art_diffs_:
            second_section_ += (
                "The following artifacts can be compared using ``difflib``.\n\n"
            )
            for art, ref, other, diff in art_diffs_:
                second_section_ += (
                    f"### {art}\n\nVersion {ref} in {self.tags[0]} and {other} in {self.tags[1]}.\n\n"
                    f"```diff\n{diff}\n```\n"
                )

        return first_section_ + "\n" + second_section_


@define
class Release:
    """Create a release associated with a repository.

    Parameters
    ----------
    tag : str
        A string identifier of the release. Commonly coincides with semantic
        or calendar versioning.
    artifacts : list[tuple[str, int]]
        A list of the latest available artifacts' names and versions in the source repository.
    created_at : datetime.datetime, optional (default ``lazyscribe._utils.utcnow()``)
        When the release was created (in UTC).
    """

    tag: str = field()
    artifacts: list[tuple[str, int]] = field()
    created_at: datetime = Factory(utcnow)

    def to_dict(self) -> dict[str, list[tuple[str, int]] | str]:
        """Serialize the release to a dictionary.

        Returns
        -------
        dict
            Represent the release, with the following keys:

            * ``tag`` (``str``): a string identifier of the release.
            * ``artifacts`` (``list[lazyscribe.artifacts.base.Artifact]``):
                a list of the latest available artifacts' names and versions in the source repository.
            * ``created_at`` (``datetime.datetime``): the creation timestamp for the release.
        """
        return {
            "tag": self.tag,
            "artifacts": self.artifacts,
            "created_at": self.created_at.isoformat(timespec="seconds"),
        }

    @classmethod
    def from_dict(cls, info: dict[str, Any]) -> Release:
        """Convert a serialized representation back to a release instance.

        Parameters
        ----------
        info : dict
            The dictionary representation of the release.

        Returns
        -------
        lazyscribe.release.Release
            The new release.
        """
        return cls(
            tag=info["tag"],
            artifacts=info["artifacts"],
            created_at=datetime.fromisoformat(info["created_at"]),
        )

    def __sub__(self, other: Release) -> ReleaseDiff:
        """Compare two releases.

        The output dataclass can be used to generate reporting.

        Parameters
        ----------
        other : lazyscribe.release.Release
            The other release object.

        Returns
        -------
        lazyscribe.release.ReleaseDiff
            A lightweight dataclass for reporting the differences between
            :py:class:`lazyscribe.release.Release` objects.
        """
        identical_: set[str] = set()
        modified_: set[tuple[str, int, int]] = set()
        unique_: set[tuple[str, int]] = set()

        other_names_: list[str] = [art[0] for art in other.artifacts]
        for art, version in self.artifacts:
            try:
                other_art_: tuple[str, int] = other.artifacts[other_names_.index(art)]
                if other_art_[1] == version:
                    identical_.add(art)
                else:
                    modified_.add((art, version, other_art_[1]))
            except ValueError:
                unique_.add((art, version))

        other_unique_: set[tuple[str, int]] = set()
        for art, version in other.artifacts:
            if art in identical_:
                continue
            if art in {i[0] for i in modified_}:
                continue
            other_unique_.add((art, version))

        return ReleaseDiff(
            tags=(self.tag, other.tag),
            identical=sorted(identical_),
            modified=sorted(modified_, key=lambda x: x[0]),
            unique=(
                sorted(unique_, key=lambda x: x[0]),
                sorted(other_unique_, key=lambda x: x[0]),
            ),
        )


def create_release(repository: Repository, tag: str) -> Release:
    """Create a release.

    A release is a collection of specific artifact versions. It is generated
    by taking the latest available version of each artifact.

    Parameters
    ----------
    repository : lazyscribe.repository.Repository
        The source repository.
    tag : str
        A string identifier of the release. Commonly coincides with semantic or calendar
        versioning.

    Returns
    -------
    lazyscribe.release.Release
        The release.
    """
    if repository.mode != "r":
        raise RuntimeError("Repository must be in read-only mode for filtering.")
    if any(art.dirty for art in repository.artifacts):
        raise RuntimeError(
            "At least one artifact has changed since it was last saved. Please save your "
            "repository and re-open it in read-only mode before filtering."
        )

    all_artifacts_ = sorted({art.name for art in repository.artifacts})
    latest: list[tuple[str, int]] = []
    for name in all_artifacts_:
        try:
            art = repository._search_artifact_versions(name)
            latest.append((name, art.version))
        except VersionNotFoundError:
            LOG.info("Artifact '%s' has no valid versions available", name)
            continue

    return Release(tag=tag, artifacts=latest)


def find_release(
    releases: list[Release],
    version: str | datetime | None = None,
    match: Literal["asof", "exact"] = "exact",
) -> Release:
    """Find a release based on tag or timestamp.

    Parameters
    ----------
    releases : list[lazyscribe.release.Release]
        The releases associated with the repository.
    version : str | datetime, optional (default None)
        The version to find. If a string is provided, the function will assume
        the value corresponds to a ``tag``. If a datetime is provided, the function
        will assume the value corresponds to a creation date. If None is provided,
        the latest release will be returned.
    match : {"asof", "exact"}, optional (default "exact")
        Matching logic. Only relevant if a datetime is provided for ``version``.
        ``exact`` will provide the release with the exact value matching ``version``.
        ``asof`` will provide the most recent release as of the ``version`` datetime
        provided.

    Returns
    -------
    lazyscribe.release.Release
        The release.

    Raises
    ------
    lazyscribe.exception.VersionNotFoundError
        Raised if a release cannot be found.
    ValueError
        Raised if the specified matching logic does not match the version type specified.
    """
    out: Release

    releases_ = sorted(releases, key=lambda x: x.created_at)
    match (match, version):
        case (_, None):
            out = releases_[-1]
        case ("exact", str() as tag):
            try:
                out = next(ver for ver in releases_ if ver.tag == tag)
            except StopIteration:
                msg = f"Cannot find release with tag '{tag}'"
                raise VersionNotFoundError(msg) from None
        case ("exact", datetime() as created_at):
            try:
                out = next(ver for ver in releases_ if ver.created_at == created_at)
            except StopIteration:
                msg = f"Cannot find release with creation date of {created_at!s}"
                raise VersionNotFoundError(msg) from None
        case ("asof", str()):
            raise ValueError(
                "Cannot perform an ``asof`` match using a tag. Please provide a "
                "``datetime.datetime`` value to perform an ``asof`` match."
            )
        case ("asof", datetime() as created_at):
            eligible_idx_ = bisect(releases_, created_at, key=attrgetter("created_at"))
            eligible_releases_ = releases_[:eligible_idx_]

            if len(eligible_releases_) == 0:
                msg = (
                    f"Creation date {created_at!s} predates the earliest release: "
                    f"'{releases_[0].tag}' ({releases_[0].created_at!s})"
                )
                raise VersionNotFoundError(msg)

            out = eligible_releases_[-1]
        case _:
            msg = "Invalid parameterization. Please provide ``exact`` or ``asof`` for ``match``."
            raise ValueError(msg)

    LOG.info(f"Found release '{out.tag}' ({out.created_at!s})")

    return out


def dump(obj: list[Release], fp: IOBase, **kwargs: Any) -> None:
    """Write the releases data.

    .. code-block:: python

        from lazyscribe import release as lzr

        releases: list[lazyscribe.release.Release]
        with open("releases.json", "w") as outfile:
            lzr.dump(releases, outfile)

    Parameters
    ----------
    obj : list[lazyscribe.release.Release]
        The list of releases.
    fp : io.IOBase
        A buffer we can write to.
    **kwargs
        Keyword arguments for ``json.dump``.
    """
    json.dump([ver.to_dict() for ver in obj], fp, **kwargs)


def dumps(obj: list[Release], **kwargs: Any) -> str:
    """Convert a list of releases to a JSON-serialized string.

    To prevent namespace confusion, we recommend importing this function
    through an alias:

    .. code-block:: python

        from lazyscribe import release as lzr

        releases: list[lzr.Release]
        out = lzr.dumps(releases)

    Parameters
    ----------
    obj : list[lazyscribe.release.Release]
        The list of releases.
    **kwargs
        Keyword arguments for ``json.dumps``.

    Returns
    -------
    str
        The JSON-serialized string.
    """
    return json.dumps([ver.to_dict() for ver in obj], **kwargs)


def load(fp: IOBase, **kwargs: Any) -> list[Release]:
    """Generate a list of releases from a file buffer.

    To prevent namespace confusion, we recommend importing this function
    through an alias:

    .. code-block:: python

        from lazyscribe import release as lzr

        with open("releases.json") as infile:
            releases = lzr.load(infile)

    Parameters
    ----------
    fp : file-like object
        A buffer that we can read using JSON.
    **kwargs
        Keyword arguments for ``json.load``

    Returns
    -------
    list[lazyscribe.release.Release]
        A list of releases.
    """
    json_data_ = json.load(fp, **kwargs)

    return [Release.from_dict(ver) for ver in json_data_]


def loads(s: str, **kwargs: Any) -> list[Release]:
    """Generate a list of releases from a string.

    To prevent namespace confusion, we recommend importing this module
    through an alias:

    .. code-block:: python

        from lazyscribe import release as lzr

        mydata = '[{"tag": "v0.1.0", "artifacts": [], "created_at": "2025-01-01T00:00:00"}]'
        releases = lzr.loads(mydata)

    Parameters
    ----------
    s : str
        The string representation of a JSON file.
    **kwargs
        Keyword arguments for ``json.loads``

    Returns
    -------
    list[lazyscribe.release.Release]
        A list of releases.
    """
    json_data_ = json.loads(s, **kwargs)

    return [Release.from_dict(ver) for ver in json_data_]


def release_from_toml(cfg: str) -> None:
    """Generate a release for supplied repositories from a configuration.

    This function will read in a TOML-compatible configuration file and look for
    the ``[tool.lazyscribe]`` table. This table must contain 1 field:

    * ``repositories`` (list): path to repository JSON files for which we want releases.

    The configuration has optional fields, including

    * ``version``: the current version of the overall project. If not supplied,
      this function will look for the ``version`` attribute of the ``[project]`` table.

    This function will read in each repository, create a new release, and write it to a ``releases.json``
    file in the same directory as the source repository JSON file.

    Suppose you have the following entry in ``pyproject.toml``:

    .. code-block:: toml

        [project]
        version = "1.0.0"

        ...

        [tool.lazyscribe]
        repositories = [
            "src/models/model-1/repository.json",
            "src/models/model-2/repository.json"
        ]

    calling

    .. code-block:: python

        import lazyscribe.release as lzr

        with open("pyproject.toml") as infile:
            release_from_toml(infile.read())

    will create two new files:

    * ``src/models/model-1/releases.json``, and
    * ``src/models/model-2/release.json``.

    Each of these files will contain a ``1.0.0`` release.

    Parameters
    ----------
    cfg : str
        String contents of the configuration file
    """
    cfg_data_ = tomli.loads(cfg)

    try:
        curr_version_ = cfg_data_["project"]["version"]
    except KeyError:
        curr_version_ = cfg_data_["tool"]["lazyscribe"]["version"]

    if (version_format_ := cfg_data_["tool"]["lazyscribe"].get("format")) is not None:
        warnings.warn(
            "Release version formats were deprecated in 2.0.1. In 3.0, the PEP-621 version will be used directly",
            DeprecationWarning,
            stacklevel=2,
        )

    repositories = cfg_data_["tool"]["lazyscribe"]["repositories"]
    for fpath in repositories:
        repo = Repository(fpath, mode="r")
        match version_format_:
            case str():
                new_release_ = create_release(repo, tag="__placeholder")
                new_release_.tag = version_format_.format(
                    version=curr_version_,
                    year=new_release_.created_at.year,
                    month=new_release_.created_at.month,
                    day=new_release_.created_at.day,
                )
            case None:
                new_release_ = create_release(repo, tag=curr_version_)
        # Read in current releases
        release_fpath = Path(fpath).parent / "releases.json"
        if release_fpath.exists():
            with open(release_fpath) as infile:
                curr_releases_ = load(infile)

            # Check if the release already exists
            try:
                _ = find_release(
                    curr_releases_, version=new_release_.tag, match="exact"
                )
            except VersionNotFoundError:
                curr_releases_.append(new_release_)
                with open(release_fpath, "w") as outfile:
                    dump(curr_releases_, outfile, indent=4)
                continue
            LOG.warning(
                "Release '%s' already exists for the repository at '%s'. Skipping...",
                new_release_.tag,
                fpath,
            )
        else:
            with open(release_fpath, "w") as outfile:
                dump([new_release_], outfile, indent=4)


def minimal_repository_from_release(
    location: Path,
    repository: Repository,
    release: Release,
) -> None:
    """Create a 'minimal' version of the lazyscribe repository based on a release.

    This function filters a repository based on the input release, copies the artifacts
    from the original location to the new location, and saves a new repository JSON file.

    The purpose of this feature is to provide users with the ability to minimize the size of
    a particular deployment package. So, if the larger :py:class:`lazyscribe.repository.Repository`
    output has the entire history of deployment, a "minimal" version contains release-specific
    artifacts more suitable for environments with file size limits.

    Parameters
    ----------
    location : str | Path
        Directory location for the new repository. Must use the same base filesystem as the
        source repository.
    repository : lazyscribe.repository.Repository
        The repository object in read-only mode.
    release : lazyscribe.release.Release
        The release to use as a filtering mechanism.
    """
    if repository.mode != "r":
        raise RuntimeError("Repository must be in read-only mode.")
    LOG.info("Creating a new repository in %s", location)
    with repository.fs.transaction:
        repo_ = repository.filter(release.artifacts)
        # Loop through each artifact and copy the values
        for art in repo_.artifacts:
            LOG.info(
                "Copying version %i of '%s' to %s",
                art.version,
                art.name,
                location / art.name,
            )
            repository.fs.mkdir(str(location / art.name), create_parents=True)
            repository.fs.copy(
                str(repository.dir / art.name / art.fname),
                f"{(location / art.name)!s}{os.sep}",
            )

        data = list(repo_)
        with repository.fs.open(str(location / "repository.json"), "w") as outfile:
            json.dump(data, outfile, sort_keys=True, indent=4)
