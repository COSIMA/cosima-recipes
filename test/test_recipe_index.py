"""Unit and integration tests for the Sphinx recipe tag/package index extension."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "docs" / "_ext"))

import recipe_index  # noqa: E402


def _write_nb(path: Path, cells: list[dict], metadata: dict | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    nb = {
        "cells": cells,
        "metadata": metadata or {},
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    path.write_text(json.dumps(nb, indent=1), encoding="utf-8")


def test_normalize_tag():
    assert recipe_index.normalize_tag("Sea Ice") == "sea-ice"
    assert recipe_index.normalize_tag("  MOM6 / ACCESS-OM3! ") == "mom6-access-om3"
    assert recipe_index.normalize_tag("   ") == ""


def test_inspect_notebook_extracts_packages_topics_and_custom_tags(tmp_path):
    nb_path = tmp_path / "03-Advanced-Recipes" / "Example_GSW.ipynb"
    _write_nb(
        nb_path,
        cells=[
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    "# Using `gsw` and Saving Output\n",
                    "\n",
                    "## Water-mass density diagnostics\n",
                ],
            },
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": [
                    "%matplotlib inline\n",
                    "import gsw\n",
                    "from xhistogram.xarray import histogram\n",
                    "import xarray as xr\n",
                    "ds.to_netcdf('intermediate.nc')\n",
                ],
            },
        ],
        metadata={"tags": ["Southern Ocean", "custom_tag"]},
    )

    entry = recipe_index.inspect_notebook(nb_path, tmp_path, "Advanced Recipes")
    assert entry.docname == "03-Advanced-Recipes/Example_GSW"
    assert entry.title == "Using gsw and Saving Output"
    assert entry.packages == ("gsw", "xhistogram")
    assert "saving-output" in entry.topics
    assert "water-mass-transformation" in entry.topics
    assert entry.custom_tags == ("custom-tag", "southern-ocean")


def test_inspect_notebook_falls_back_to_h2_and_filename(tmp_path):
    h2_path = tmp_path / "01-Cooking-Tutorials" / "02-Advanced" / "H2_Only.ipynb"
    _write_nb(
        h2_path,
        cells=[
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": ["## Apply a function to every gridpoint\n"],
            }
        ],
    )
    entry_h2 = recipe_index.inspect_notebook(h2_path, tmp_path, "Cooking Tutorials")
    assert entry_h2.title == "Apply a function to every gridpoint"

    plain_path = tmp_path / "02-Easy-Recipes" / "No_Heading_Here.ipynb"
    _write_nb(
        plain_path,
        cells=[
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": ["!echo shell magic\n", "def broken syntax(\n"],
            }
        ],
    )
    entry_plain = recipe_index.inspect_notebook(plain_path, tmp_path, "Easy Recipes")
    assert entry_plain.title == "No Heading Here"
    assert entry_plain.packages == ()


def test_generate_recipe_index_is_idempotent(tmp_path):
    nb_path = tmp_path / "02-Easy-Recipes" / "Sample.ipynb"
    _write_nb(
        nb_path,
        cells=[
            {"cell_type": "markdown", "metadata": {}, "source": ["# Sample Recipe\n"]},
            {
                "cell_type": "code",
                "metadata": {},
                "execution_count": None,
                "outputs": [],
                "source": ["import gsw\n", "ds.to_zarr('out.zarr')\n"],
            },
        ],
        metadata={"cosima": {"tags": ["Southern Ocean"]}},
    )

    app = SimpleNamespace(srcdir=str(tmp_path))
    recipe_index.generate_recipe_index(app)
    out_file = tmp_path / "recipe-index.rst"
    assert out_file.exists()
    text = out_file.read_text(encoding="utf-8")
    assert ":doc:`Sample Recipe <02-Easy-Recipes/Sample>`" in text
    assert "Gibbs SeaWater (gsw)" in text
    assert "Saving intermediate output" in text
    assert ".. _recipe-custom-southern-ocean:" in text

    mtime_before = out_file.stat().st_mtime_ns
    recipe_index.generate_recipe_index(app)
    assert out_file.stat().st_mtime_ns == mtime_before


def test_collect_recipes_on_live_cookbook():
    entries = recipe_index.collect_recipes(REPO_ROOT)
    assert len(entries) >= 40
    assert all(entry.title for entry in entries)
    gsw_docs = {entry.docname for entry in entries if "gsw" in entry.packages}
    assert "03-Advanced-Recipes/Surface_Water_Mass_Transformation" in gsw_docs
    assert "03-Advanced-Recipes/Neutral_density" in gsw_docs
    assert len(gsw_docs) >= 5

    saving_docs = {
        entry.docname for entry in entries if "saving-output" in entry.topics
    }
    assert "03-Advanced-Recipes/Surface_Water_Mass_Transformation" in saving_docs
    assert "03-Advanced-Recipes/Particle_tracking_with_Parcels" in saving_docs

    rendered = recipe_index.render_recipe_index_rst(entries)
    assert "Index by Package" in rendered
    assert "Index by Topic & Technique" in rendered
    assert "All Tutorials & Recipes" in rendered
