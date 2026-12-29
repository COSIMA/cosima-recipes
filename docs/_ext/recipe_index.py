"""Sphinx extension that auto-generates a recipe index by package and topic/tag.

Scans all Jupyter notebooks under the COSIMA Cookbook sections at Sphinx
``builder-inited`` time and writes ``recipe-index.rst`` in the Sphinx source
directory. Notebooks are indexed from three complementary sources:

1. **Packages**: extracted automatically via Python's :mod:`ast` from code cells.
2. **Topics & techniques**: detected automatically from code patterns (e.g.,
   saving output with ``.to_netcdf``/``.to_zarr``, Dask chunking, regridding)
   and notebook headings.
3. **Author-defined notebook tags**: optional list of strings in top-level
   notebook metadata (``metadata.tags`` or ``metadata.cosima.tags``).
"""

from __future__ import annotations

import ast
import json
import re
import warnings
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

SECTION_DIRS: tuple[tuple[str, str], ...] = (
    ("01-Cooking-Tutorials", "Cooking Tutorials"),
    ("02-Easy-Recipes", "Easy Recipes"),
    ("03-Advanced-Recipes", "Advanced Recipes"),
    ("04-Regional-Specialties", "Regional Specialties"),
)

# Domain-relevant scientific packages worth indexing explicitly.
# Ubiquitous boilerplate (os, sys, warnings, matplotlib, numpy, xarray) is
# intentionally omitted from the package index so users can quickly find
# recipes that demonstrate specific ecosystem libraries.
INDEXED_PACKAGES: dict[str, str] = {
    "access_nri_intake": "access-nri-intake",
    "cartopy": "cartopy",
    "cf_xarray": "cf_xarray",
    "cftime": "cftime",
    "cmocean": "cmocean",
    "dask": "dask",
    "eofs": "eofs",
    "gsw": "Gibbs SeaWater (gsw)",
    "intake": "intake",
    "intake_esm": "intake-esm",
    "metpy": "MetPy (metpy)",
    "palettable": "palettable",
    "parcels": "Parcels (parcels)",
    "pint": "Pint (pint)",
    "pint_xarray": "pint-xarray",
    "polars": "Polars (polars)",
    "pygamma_n": "pygamma_n",
    "regionate": "regionate",
    "regional_mom6": "regional-mom6",
    "scipy": "SciPy (scipy)",
    "sectionate": "sectionate",
    "sklearn": "scikit-learn (sklearn)",
    "tqdm": "tqdm",
    "xbudget": "xbudget",
    "xesmf": "xESMF (xesmf)",
    "xgcm": "xgcm",
    "xhistogram": "xhistogram",
    "xmovie": "xmovie",
}

# Canonical labels for auto-detected topics/techniques.
TOPIC_LABELS: dict[str, str] = {
    "animations": "Animations",
    "cartopy-maps": "Cartopy maps & projections",
    "dask-chunking": "Dask & distributed computing",
    "heat-and-budgets": "Heat & tracer budgets",
    "mom6": "MOM6 & ACCESS-OM3",
    "observations": "Model-observation comparisons",
    "overturning-and-transport": "Overturning, streamfunctions & transports",
    "regridding": "Horizontal regridding",
    "saving-output": "Saving intermediate output",
    "sea-ice": "Sea ice",
    "spatial-and-vertical-sections": "Spatial selection, transects & vertical structure",
    "velocities-and-eddies": "Velocities, vorticity & eddies",
    "water-mass-transformation": "Water-mass & density analysis",
}


@dataclass(frozen=True)
class RecipeEntry:
    """Indexed metadata extracted from a single cookbook notebook."""

    docname: str
    title: str
    section: str
    packages: tuple[str, ...]
    topics: tuple[str, ...]
    custom_tags: tuple[str, ...]


def normalize_tag(raw: str) -> str:
    """Normalize a tag string into a lowercase hyphenated slug."""
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", raw.strip().lower()).strip("-")
    return cleaned


def _escape_rst_text(text: str) -> str:
    """Escape characters that break ``:doc:`Title <target>``` syntax."""
    text = text.replace("`", "")
    text = text.replace("<", "(").replace(">", ")")
    return " ".join(text.split())


def _extract_title(nb: dict, fallback_path: Path) -> str:
    """Return the first Markdown heading (H1 preferred, H2/H3 fallback)."""
    first_sub: str | None = None
    for cell in nb.get("cells", []):
        if cell.get("cell_type") != "markdown":
            continue
        source = "".join(cell.get("source", []))
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith("# "):
                title = _escape_rst_text(stripped[2:])
                if title:
                    return title
            elif first_sub is None and (
                stripped.startswith("## ") or stripped.startswith("### ")
            ):
                candidate = _escape_rst_text(stripped.lstrip("#").strip())
                if candidate:
                    first_sub = candidate
    if first_sub:
        return first_sub
    return _escape_rst_text(fallback_path.stem.replace("_", " ").replace("-", " "))


def _extract_imports(code_cells: Iterable[str]) -> set[str]:
    """Parse Python code cells with ``ast`` and return top-level module names."""
    modules: set[str] = set()
    for src in code_cells:
        clean_lines = [
            line
            for line in src.splitlines()
            if not line.lstrip().startswith(("%", "!"))
        ]
        if not clean_lines:
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                tree = ast.parse("\n".join(clean_lines))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules.add(node.module.split(".")[0])
    return modules


def _extract_headings_text(nb: dict, fallback_path: Path) -> str:
    """Collect filename stem plus Markdown headings for high-precision topic matching."""
    parts = [fallback_path.stem.replace("_", " ").replace("-", " ")]
    for cell in nb.get("cells", []):
        if cell.get("cell_type") != "markdown":
            continue
        for line in "".join(cell.get("source", [])).splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                parts.append(stripped.lstrip("#").strip())
    return "\n".join(parts)


def _detect_topics(
    imports: set[str], code_text: str, headings_text: str
) -> list[str]:
    """Detect high-signal cookbook topics and code techniques."""
    topics: set[str] = set()

    if re.search(r"\.to_(?:netcdf|zarr|csv|parquet)\s*\(", code_text):
        topics.add("saving-output")

    if "dask" in imports and (
        re.search(r"\bClient\s*\(", code_text)
        or re.search(r"\.chunk\s*\(", code_text)
        or re.search(r"\bchunking\b|\bdask\b", headings_text, re.I)
    ):
        topics.add("dask-chunking")

    if "cartopy" in imports:
        topics.add("cartopy-maps")

    if "xmovie" in imports or re.search(r"\bFuncAnimation\b", code_text):
        topics.add("animations")

    if "xesmf" in imports or re.search(r"\bRegridder\b|\bregrid", headings_text, re.I):
        topics.add("regridding")

    if re.search(r"\bsea[\s_-]?ice\b", headings_text, re.I):
        topics.add("sea-ice")

    if "gsw" in imports or "pygamma_n" in imports or re.search(
        r"water[\s_-]?mass|isopycnal|potential density|neutral density|temperature[\s_-]?salinity",
        headings_text,
        re.I,
    ):
        topics.add("water-mass-transformation")

    if "sectionate" in imports or re.search(
        r"\boverturning\b|\bstreamfunction\b|\btransport\b",
        headings_text,
        re.I,
    ):
        topics.add("overturning-and-transport")

    if re.search(
        r"\bvelocit(?:y|ies)\b|\bvorticity\b|\beddy\b|\bkinetic energy\b|\bgeostrophic\b|\bcurrents?\b",
        headings_text,
        re.I,
    ):
        topics.add("velocities-and-eddies")

    if "xbudget" in imports or re.search(
        r"\bheat budget|\bheat transport|\bbudgets?\b",
        headings_text,
        re.I,
    ):
        topics.add("heat-and-budgets")

    if re.search(
        r"\bwoa13\b|\bobserv(?:ation(?:s|al)?|ed)\b|\bobs\b",
        headings_text,
        re.I,
    ):
        topics.add("observations")

    if "regional_mom6" in imports or re.search(
        r"\bmom6\b|\baccess-om3\b",
        headings_text,
        re.I,
    ):
        topics.add("mom6")

    if re.search(
        r"spatial selection|transect|cross-slope|along-isobath|along-slope|hovm|vertical layer|mixed layer|ocean bottom|nearest neighbour",
        headings_text,
        re.I,
    ):
        topics.add("spatial-and-vertical-sections")

    return sorted(topics)


def _extract_custom_tags(nb: dict) -> list[str]:
    """Read optional author-defined notebook tags from notebook metadata."""
    meta = nb.get("metadata", {})
    raw_tags: list[str] = []
    for candidate in (
        meta.get("tags"),
        meta.get("cosima", {}).get("tags")
        if isinstance(meta.get("cosima"), dict)
        else None,
    ):
        if isinstance(candidate, list):
            for item in candidate:
                if isinstance(item, str):
                    slug = normalize_tag(item)
                    if slug:
                        raw_tags.append(slug)
    return sorted(set(raw_tags))


def inspect_notebook(notebook_path: Path, docs_root: Path, section: str) -> RecipeEntry:
    """Extract indexed packages, topics, and custom tags from one notebook."""
    nb = json.loads(notebook_path.read_text(encoding="utf-8"))
    code_cells = [
        "".join(cell.get("source", []))
        for cell in nb.get("cells", [])
        if cell.get("cell_type") == "code"
    ]
    code_text = "\n".join(code_cells)
    imports = _extract_imports(code_cells)
    packages = tuple(sorted(pkg for pkg in imports if pkg in INDEXED_PACKAGES))
    headings_text = _extract_headings_text(nb, notebook_path)
    topics = tuple(_detect_topics(imports, code_text, headings_text))
    custom_tags = tuple(_extract_custom_tags(nb))
    docname = notebook_path.relative_to(docs_root).with_suffix("").as_posix()
    title = _extract_title(nb, notebook_path)
    return RecipeEntry(
        docname=docname,
        title=title,
        section=section,
        packages=packages,
        topics=topics,
        custom_tags=custom_tags,
    )


def collect_recipes(docs_root: Path) -> list[RecipeEntry]:
    """Discover and inspect all notebooks across the Cookbook section folders."""
    entries: list[RecipeEntry] = []
    for folder, section_label in SECTION_DIRS:
        section_dir = docs_root / folder
        if not section_dir.is_dir():
            continue
        for nb_path in sorted(section_dir.rglob("*.ipynb")):
            if ".ipynb_checkpoints" in nb_path.parts:
                continue
            entries.append(inspect_notebook(nb_path, docs_root, section_label))
    return entries


def _heading(title: str, char: str) -> list[str]:
    return [title, char * len(title), ""]


def render_recipe_index_rst(entries: list[RecipeEntry]) -> str:
    """Render the complete ``recipe-index.rst`` document from indexed entries."""
    by_pkg: dict[str, list[RecipeEntry]] = defaultdict(list)
    by_topic: dict[str, list[RecipeEntry]] = defaultdict(list)
    by_custom: dict[str, list[RecipeEntry]] = defaultdict(list)

    for entry in entries:
        for pkg in entry.packages:
            by_pkg[pkg].append(entry)
        for topic in entry.topics:
            by_topic[topic].append(entry)
        for tag in entry.custom_tags:
            by_custom[tag].append(entry)

    lines: list[str] = [
        ".. This file is auto-generated at Sphinx build time by docs/_ext/recipe_index.py.",
        "",
    ]
    lines.extend(_heading("Recipe Index", "="))
    lines.extend(
        [
            "Browse all tutorials and recipes by **Python package**, **topic or technique**,",
            "or **author-defined tag** to locate reusable examples (such as using Gibbs SeaWater",
            "(``gsw``), regridding with ``xesmf``, or saving intermediate output files).",
            "",
            "This index is generated automatically when the documentation builds from",
            "notebook imports, headings/code patterns, and optional ``metadata.tags``",
            "entries (see :doc:`guidelines` for how to add custom tags to a recipe).",
            "",
        ]
    )

    if not entries:
        lines.append("No notebooks were found during this documentation build.")
        lines.append("")
        return "\n".join(lines)

    # Quick jump links
    lines.extend(_heading("Quick Jump", "-"))
    if by_pkg:
        pkg_links = ", ".join(
            f":ref:`{INDEXED_PACKAGES[pkg]} ({len(by_pkg[pkg])}) <recipe-pkg-{normalize_tag(pkg)}>`"
            for pkg in sorted(by_pkg, key=lambda p: INDEXED_PACKAGES[p].lower())
        )
        lines.append(f"**Packages:** {pkg_links}")
        lines.append("")
    if by_topic:
        topic_links = ", ".join(
            f":ref:`{TOPIC_LABELS.get(topic, topic)} ({len(by_topic[topic])}) <recipe-tag-{topic}>`"
            for topic in sorted(
                by_topic, key=lambda t: TOPIC_LABELS.get(t, t).lower()
            )
        )
        lines.append(f"**Topics & techniques:** {topic_links}")
        lines.append("")
    if by_custom:
        custom_links = ", ".join(
            f":ref:`{tag} ({len(by_custom[tag])}) <recipe-custom-{tag}>`"
            for tag in sorted(by_custom)
        )
        lines.append(f"**Author tags:** {custom_links}")
        lines.append("")

    # Index by Package
    if by_pkg:
        lines.extend(_heading("Index by Package", "-"))
        for pkg in sorted(by_pkg, key=lambda p: INDEXED_PACKAGES[p].lower()):
            label = INDEXED_PACKAGES[pkg]
            lines.append(f".. _recipe-pkg-{normalize_tag(pkg)}:")
            lines.append("")
            lines.extend(_heading(label, "~"))
            for entry in by_pkg[pkg]:
                lines.append(
                    f"- :doc:`{entry.title} <{entry.docname}>` *({entry.section})*"
                )
            lines.append("")

    # Index by Topic & Technique
    if by_topic:
        lines.extend(_heading("Index by Topic & Technique", "-"))
        for topic in sorted(
            by_topic, key=lambda t: TOPIC_LABELS.get(t, t).lower()
        ):
            label = TOPIC_LABELS.get(topic, topic)
            lines.append(f".. _recipe-tag-{topic}:")
            lines.append("")
            lines.extend(_heading(label, "~"))
            for entry in by_topic[topic]:
                lines.append(
                    f"- :doc:`{entry.title} <{entry.docname}>` *({entry.section})*"
                )
            lines.append("")

    # Optional Author-Defined Tags section
    if by_custom:
        lines.extend(_heading("Index by Author Tag", "-"))
        for tag in sorted(by_custom):
            lines.append(f".. _recipe-custom-{tag}:")
            lines.append("")
            lines.extend(_heading(tag, "~"))
            for entry in by_custom[tag]:
                lines.append(
                    f"- :doc:`{entry.title} <{entry.docname}>` *({entry.section})*"
                )
            lines.append("")

    # Full Recipes Summary Table
    lines.extend(_heading("All Tutorials & Recipes", "-"))
    lines.extend(
        [
            ".. list-table::",
            "   :header-rows: 1",
            "   :widths: 35 15 25 25",
            "",
            "   * - Notebook",
            "     - Section",
            "     - Packages",
            "     - Topics & Tags",
        ]
    )
    for entry in entries:
        pkg_cell = (
            ", ".join(f"``{p}``" for p in entry.packages) if entry.packages else "--"
        )
        all_tags = [TOPIC_LABELS.get(t, t) for t in entry.topics] + list(
            entry.custom_tags
        )
        tag_cell = ", ".join(all_tags) if all_tags else "--"
        lines.extend(
            [
                f"   * - :doc:`{entry.title} <{entry.docname}>`",
                f"     - {entry.section}",
                f"     - {pkg_cell}",
                f"     - {tag_cell}",
            ]
        )
    lines.append("")

    return "\n".join(lines)


def generate_recipe_index(app) -> None:
    """Sphinx ``builder-inited`` hook to write ``recipe-index.rst``."""
    docs_root = Path(app.srcdir)
    entries = collect_recipes(docs_root)
    content = render_recipe_index_rst(entries)
    out_path = docs_root / "recipe-index.rst"
    if out_path.exists() and out_path.read_text(encoding="utf-8") == content:
        return
    out_path.write_text(content, encoding="utf-8")


def setup(app) -> dict[str, object]:
    """Register the COSIMA recipe-index generator with Sphinx."""
    app.connect("builder-inited", generate_recipe_index)
    return {
        "version": "1.0",
        "parallel_read_safe": True,
        "parallel_write_safe": True,
    }
