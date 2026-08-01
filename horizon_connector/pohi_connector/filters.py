"""Runtime discovery of the listing page's exposed filters.

The evidence listing is a Drupal view whose filter form is rendered server-side.
Rather than hardcoding query parameter names -- which are an implementation
detail of the site and can change -- we read the form and learn them. Config is
then written in the labels a human sees on the page ("Phase"), and translated
into whatever parameter the form actually uses ("field_phase_target_id").
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

# Form plumbing that is never a user-facing filter.
IGNORED_PARAMS = frozenset({"form_id", "form_build_id", "form_token", "op", "page", "order", "sort_by", "sort_order"})
# Drupal renders its "no filter applied" choice with one of these values.
PLACEHOLDER_VALUES = frozenset({"", "all", "any", "none", "_none"})
PLACEHOLDER_LABELS = frozenset({"any", "all", "none", "select", "please select"})
TEXTUAL_INPUTS = frozenset({"text", "search", "date", "number", "tel", "url", "email", ""})


def normalise(text: str) -> str:
    """Fold a label to a comparison key: lowercase, alphanumerics only."""
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


@dataclass
class ExposedFilter:
    label: str
    param: str
    kind: str  # "select" or "text"
    options: dict[str, str] = field(default_factory=dict)  # visible label -> submitted value

    @property
    def is_free_text(self) -> bool:
        return self.kind == "text"

    def resolve(self, wanted: str) -> str:
        """Translate a human-written filter value into the value to submit."""
        if self.is_free_text:
            return wanted

        target = normalise(wanted)
        if not target:
            raise ValueError(f"Empty value given for filter {self.label!r}")

        exact = [v for label, v in self.options.items() if normalise(label) == target]
        if len(exact) == 1:
            return exact[0]

        # Allow abbreviating a long option, e.g. "Phase 2" for
        # "Phase 2 Horizon IT System" -- but only when it is unambiguous.
        partial = {label: v for label, v in self.options.items() if target in normalise(label)}
        if len(partial) == 1:
            return next(iter(partial.values()))
        if len(partial) > 1:
            raise ValueError(
                f"Value {wanted!r} is ambiguous for filter {self.label!r}; it matches: "
                + ", ".join(sorted(partial))
            )
        # Some values are legitimately raw IDs already.
        if wanted in self.options.values():
            return wanted
        raise ValueError(
            f"No option {wanted!r} for filter {self.label!r}. Available options: "
            + (", ".join(sorted(self.options)) or "(none found)")
        )


def _find_exposed_form(soup: BeautifulSoup) -> Tag | None:
    """Locate the views exposed filter form, most specific signal first."""
    for selector in (
        "form[class*='views-exposed-form']",
        "form[id*='views-exposed-form']",
        "form[data-drupal-selector*='views-exposed-form']",
    ):
        form = soup.select_one(selector)
        if form is not None:
            return form

    # Fall back to whichever GET form carries the most named controls.
    candidates = [
        form
        for form in soup.find_all("form")
        if (form.get("method") or "get").lower() == "get"
    ]
    if not candidates:
        candidates = soup.find_all("form")
    if not candidates:
        return None
    return max(candidates, key=lambda f: len(f.find_all(["select", "input", "textarea"])))


def _label_for(control: Tag, form: Tag) -> str:
    """Best-effort human label for a form control."""
    control_id = control.get("id")
    if control_id:
        label = form.find("label", attrs={"for": control_id})
        if label and label.get_text(strip=True):
            return label.get_text(" ", strip=True)

    parent_label = control.find_parent("label")
    if parent_label and parent_label.get_text(strip=True):
        return parent_label.get_text(" ", strip=True)

    for attr in ("aria-label", "placeholder", "title"):
        value = control.get(attr)
        if value:
            return str(value)

    # A wrapper div usually holds exactly one control and its label.
    wrapper = control.find_parent(["div", "fieldset", "li"])
    if wrapper is not None:
        label = wrapper.find("label")
        if label and label.get_text(strip=True):
            return label.get_text(" ", strip=True)

    return str(control.get("name") or "")


def _select_options(control: Tag) -> dict[str, str]:
    options: dict[str, str] = {}
    for option in control.find_all("option"):
        value = (option.get("value") or "").strip()
        text = option.get_text(" ", strip=True)
        cleaned = text.strip("- ").strip()
        if value.lower() in PLACEHOLDER_VALUES or normalise(cleaned) in {normalise(p) for p in PLACEHOLDER_LABELS}:
            continue
        if not text:
            continue
        options[text] = value
    return options


def discover(html: str) -> dict[str, ExposedFilter]:
    """Parse a listing page and return its filters, keyed by normalised label."""
    soup = BeautifulSoup(html, "lxml")
    form = _find_exposed_form(soup)
    if form is None:
        return {}

    found: dict[str, ExposedFilter] = {}
    for control in form.find_all(["select", "input", "textarea"]):
        name = (control.get("name") or "").strip()
        if not name or name in IGNORED_PARAMS:
            continue

        if control.name == "input":
            input_type = (control.get("type") or "text").lower()
            if input_type not in TEXTUAL_INPUTS:
                continue  # hidden, submit, checkbox, radio -- not a value we set
            kind, options = "text", {}
        elif control.name == "textarea":
            kind, options = "text", {}
        else:
            kind = "select"
            options = _select_options(control)

        label = _label_for(control, form).strip() or name
        key = normalise(label)
        # Duplicate labels: keep the richer control (a select beats a text box).
        existing = found.get(key)
        if existing is not None and existing.kind == "select" and kind != "select":
            continue
        found[key] = ExposedFilter(label=label, param=name, kind=kind, options=options)

    return found


def build_params(wanted: dict[str, str], discovered: dict[str, ExposedFilter]) -> dict[str, str]:
    """Turn `{label: value}` config into `{query_param: value}`.

    Raises ValueError with the available names/options when something does not
    match, so a typo in config produces a useful message rather than a silently
    unfiltered 5,000-document crawl.
    """
    params: dict[str, str] = {}
    for label, value in wanted.items():
        key = normalise(label)
        entry = discovered.get(key)
        if entry is None:
            matches = [f for k, f in discovered.items() if key and key in k]
            if len(matches) == 1:
                entry = matches[0]
            else:
                available = ", ".join(sorted(f.label for f in discovered.values())) or "(none discovered)"
                raise ValueError(f"No filter named {label!r} on the page. Available filters: {available}")
        params[entry.param] = entry.resolve(value)
    return params


def describe(discovered: dict[str, ExposedFilter]) -> str:
    """Render discovered filters for the `filters` subcommand."""
    if not discovered:
        return "No exposed filters found on the listing page."

    lines: list[str] = []
    for entry in sorted(discovered.values(), key=lambda f: f.label.lower()):
        lines.append(f"{entry.label}")
        lines.append(f"    parameter: {entry.param}   type: {entry.kind}")
        if entry.kind == "select":
            if entry.options:
                lines.append(f"    options ({len(entry.options)}):")
                lines.extend(f"      - {label}" for label in sorted(entry.options))
            else:
                lines.append("    options: (none found)")
        else:
            lines.append("    options: free text")
        lines.append("")
    return "\n".join(lines).rstrip()
