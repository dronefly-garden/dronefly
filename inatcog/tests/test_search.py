"""Tests for site search results as embed text and plain select options."""

import re

from dronefly.core.formatters.constants import WWW_BASE_URL
from dronefly.core.parsers.url import PAT_USER_LINK

from inatcog.commands.search import make_search_option
from inatcog.search import (
    SearchResult,
    get_place,
    get_project,
    get_result,
    get_taxon,
    get_taxon2,
    get_user,
)

SPECIES_TAXON = {
    "id": 4,
    "name": "Corvus corax",
    "rank": "species",
    "rank_level": 10,
    "is_active": True,
    "preferred_common_name": "Common Raven",
}
CLASS_TAXON = {
    "id": 3,
    "name": "Aves",
    "rank": "class",
    "rank_level": 60,
    "is_active": True,
    "preferred_common_name": "Birds",
}


def test_taxon_option_label_is_plain_text():
    result = get_result({"type": "Taxon", "record": SPECIES_TAXON})
    assert result.label == "Corvus corax (Common Raven)"
    assert "*" not in result.label
    # Embeds render masked-link text literally, so the link label is plain.
    assert result.text == (
        f":green_circle: [Corvus corax (Common Raven)]({WWW_BASE_URL}/taxa/4)"
    )
    assert result.description == f"{WWW_BASE_URL}/taxa/4"


def test_ranked_taxon_option_label_keeps_rank():
    result = get_taxon({"record": CLASS_TAXON})
    assert result.label == "Class Aves (Birds)"


def test_same_name_taxa_at_different_ranks_have_distinct_option_labels():
    genus = {
        "id": 10,
        "name": "Taraxacum",
        "rank": "genus",
        "is_active": True,
        "preferred_common_name": "Dandelions",
    }
    section = dict(genus, id=11, rank="section")
    assert get_taxon({"record": genus}).label == "Genus Taraxacum (Dandelions)"
    assert get_taxon({"record": section}).label == "Section Taraxacum (Dandelions)"


def test_inactive_taxon_option_label_is_plain_text():
    result = get_taxon2(dict(SPECIES_TAXON, is_active=False))
    assert result.label.startswith("Corvus corax (Common Raven)")
    assert "Inactive Taxon" in result.label
    assert "*" not in result.label


def test_taxon_option_from_result_has_no_markdown():
    option = make_search_option(get_taxon({"record": SPECIES_TAXON}), 0)
    assert option.label == "Corvus corax (Common Raven)"


def test_user_option_label_is_plain_text():
    result = get_result(
        {
            "type": "User",
            "record": {"id": 1, "login": "john_doe", "name": "John Doe"},
        }
    )
    assert result.label == "John Doe (john_doe)"
    assert "\\" not in result.label
    assert result.text == (
        ":bust_in_silhouette: [John Doe (john_doe)]" f"({WWW_BASE_URL}/people/john_doe)"
    )
    assert result.description == f"{WWW_BASE_URL}/people/john_doe"


def test_user_option_label_without_name_is_plain_login():
    result = get_user({"record": {"id": 1, "login": "john_doe"}})
    assert result.label == "john_doe"


def test_user_result_text_matches_user_link_pattern():
    result = get_user({"record": {"id": 1, "login": "john_doe", "name": "John Doe"}})
    mat = re.search(PAT_USER_LINK, result.text)
    assert mat
    assert (mat["user_id"] or mat["login"]) == "john_doe"


def test_place_option_label_and_text():
    result = get_place({"record": {"id": 5, "display_name": "Some Place, CA"}})
    assert result.label == "Some Place, CA"
    assert result.text == (f":round_pushpin: [Some Place, CA]({WWW_BASE_URL}/places/5)")
    assert result.description == f"{WWW_BASE_URL}/places/5"


def test_project_option_label_and_text():
    result = get_project({"record": {"id": 7, "title": "Some Project"}})
    assert result.label == "Some Project"
    assert result.text == (f":briefcase: [Some Project]({WWW_BASE_URL}/projects/7)")
    assert result.description == f"{WWW_BASE_URL}/projects/7"


def test_result_labels_are_plain_text():
    results = [
        get_result({"type": "Taxon", "record": SPECIES_TAXON}),
        get_result(
            {
                "type": "User",
                "record": {"id": 1, "login": "john_doe", "name": "John Doe"},
            }
        ),
        get_result(
            {"type": "Place", "record": {"id": 5, "display_name": "Some_Place, CA"}}
        ),
        get_result({"type": "Project", "record": {"id": 7, "title": "Some_Project"}}),
    ]
    for result in results:
        assert "*" not in result.label
        assert "\\" not in result.label


def test_result_link_texts_are_plain():
    place = get_place({"record": {"id": 5, "display_name": "Some_Place, CA"}})
    assert place.text == (f":round_pushpin: [Some_Place, CA]({WWW_BASE_URL}/places/5)")
    assert place.label == "Some_Place, CA"
    project = get_project({"record": {"id": 7, "title": "Some_Project"}})
    assert project.text == (f":briefcase: [Some_Project]({WWW_BASE_URL}/projects/7)")
    assert project.label == "Some_Project"
    for result in (place, project):
        assert "\\" not in result.text
        assert "*" not in result.text


def test_make_search_option_uses_plain_label_and_description():
    result = SearchResult(
        text="[ignored](x)",
        label="Corvus corax (Common Raven)",
        description=f"{WWW_BASE_URL}/taxa/4",
    )
    option = make_search_option(result, 3)
    assert option.label == "Corvus corax (Common Raven)"
    assert option.value == "3"
    assert option.description == f"{WWW_BASE_URL}/taxa/4"


def test_make_search_option_truncates_long_label_and_description():
    result = SearchResult(text="", label="x" * 150, description="y" * 150)
    option = make_search_option(result, 0)
    assert len(option.label) == 100
    assert len(option.description) == 100


def test_make_search_option_falls_back_for_empty_label():
    option = make_search_option(SearchResult(text="", label=""), 4)
    assert option.label == "Result 5"
    assert option.description is None
