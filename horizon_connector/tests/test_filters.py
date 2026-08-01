import pytest

from pohi_connector import filters


def test_discovers_all_six_exposed_filters(listing_html):
    found = filters.discover(listing_html)
    labels = {f.label for f in found.values()}
    assert labels == {
        "Search evidence",
        "Evidence uploaded since",
        "Evidence type",
        "Witness",
        "Evidence category",
        "Phase",
    }


def test_form_plumbing_is_not_treated_as_a_filter(listing_html):
    params = {f.param for f in filters.discover(listing_html).values()}
    assert "form_build_id" not in params
    assert "form_id" not in params
    assert "op" not in params


def test_learns_parameter_names_and_options(listing_html):
    phase = filters.discover(listing_html)["phase"]
    assert phase.param == "field_phase_target_id"
    assert phase.kind == "select"
    assert phase.options["Phase 2 Horizon IT System"] == "33"
    # The "- Any -" placeholder is not a real choice.
    assert not any(label.strip("- ") == "Any" for label in phase.options)


def test_free_text_and_date_filters_pass_through(listing_html):
    found = filters.discover(listing_html)
    assert found["searchevidence"].is_free_text
    assert found["evidenceuploadedsince"].is_free_text
    assert found["searchevidence"].resolve("Horizon") == "Horizon"


def test_build_params_translates_labels_to_query_string(listing_html):
    found = filters.discover(listing_html)
    params = filters.build_params(
        {"Phase": "Phase 2 Horizon IT System", "Evidence type": "Witness Statement"}, found
    )
    assert params == {"field_phase_target_id": "33", "field_evidence_type_target_id": "12"}


def test_unambiguous_abbreviations_are_accepted(listing_html):
    found = filters.discover(listing_html)
    assert found["phase"].resolve("Phase 2") == "33"


def test_ambiguous_value_is_rejected_rather_than_guessed(listing_html):
    found = filters.discover(listing_html)
    with pytest.raises(ValueError, match="ambiguous"):
        found["phase"].resolve("Statements")


def test_unknown_option_lists_what_is_available(listing_html):
    found = filters.discover(listing_html)
    with pytest.raises(ValueError, match="Phase 2 Horizon IT System"):
        found["phase"].resolve("Phase 99")


def test_unknown_filter_name_lists_what_is_available(listing_html):
    found = filters.discover(listing_html)
    with pytest.raises(ValueError, match="Available filters"):
        filters.build_params({"Nonsense": "x"}, found)


def test_missing_form_yields_no_filters():
    assert filters.discover("<html><body><p>nothing here</p></body></html>") == {}
