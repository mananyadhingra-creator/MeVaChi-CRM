import re


INDIAN_MOBILE_PATTERN = re.compile(
    r"(?<![0-9])"
    r"(?:(?:\+?91|0)[\s().-]*)?"
    r"([6-9](?:[\s().-]*[0-9]){9})"
    r"(?![0-9])"
)

GENERIC_LABELS = {
    "contact",
    "contact person",
    "contact prsn",
    "contact person name",
    "mobile",
    "phone",
    "number"
}


def normalize_indian_mobile(raw_number):
    if not raw_number:
        return None

    digits = re.sub(r"[^0-9]", "", str(raw_number))

    if len(digits) == 10:
        mobile = digits
    elif len(digits) == 11 and digits.startswith("0"):
        mobile = digits[1:]
    elif len(digits) == 12 and digits.startswith("91"):
        mobile = digits[2:]
    else:
        return None

    if not re.fullmatch(r"[6-9][0-9]{9}", mobile):
        return None

    return "+91" + mobile


def _clean_contact_name(value):
    if not value:
        return None

    name = value.strip(" \t\r\n-??:,;/.")

    # Remove generic labels appended after a person's name.
    name = re.sub(
        r"\s+(?:contact\s*person|contact\s*prsn|contact|mobile|phone|number)\s*$",
        "",
        name,
        flags=re.IGNORECASE
    ).strip()

    if not name or len(name) > 50:
        return None

    if re.search(r"[0-9]", name):
        return None

    if name.lower() in GENERIC_LABELS:
        return None

    if not re.fullmatch(r"[A-Za-z][A-Za-z .'-]*", name):
        return None

    return name

def _extract_prefix_name(text):
    """
    Example: Tirath-9876543210 -> Tirath
    """

    match = re.search(
        r"([A-Za-z][A-Za-z .'-]{0,49})\s*[-â€“â€”:]\s*$",
        text
    )

    if not match:
        return None

    return _clean_contact_name(match.group(1))


def _extract_suffix_name(text):
    """
    Examples:
    9876543210 (Riya)
    9876543210 - Rahul
    """

    bracket_match = re.match(
        r"\s*\(([^()]*)\)",
        text
    )

    if bracket_match:
        return _clean_contact_name(bracket_match.group(1))

    label_match = re.match(
        r"\s*[-â€“â€”:]\s*([A-Za-z][A-Za-z .'-]{0,49})",
        text
    )

    if label_match:
        return _clean_contact_name(label_match.group(1))

    return None


def extract_phone_numbers(raw_value):
    """
    Extract valid Indian mobile numbers from a CRM phone field.

    Duplicate normalized numbers are returned once, but all
    associated contact names and raw formats are preserved.
    """

    if raw_value is None:
        return []

    text = str(raw_value).strip()

    if not text:
        return []

    matches = list(INDIAN_MOBILE_PATTERN.finditer(text))

    results = []
    number_map = {}

    for index, match in enumerate(matches):

        raw_number = match.group(0)
        normalized = normalize_indian_mobile(raw_number)

        if not normalized:
            continue

        previous_end = (
            matches[index - 1].end()
            if index > 0
            else 0
        )

        prefix_text = text[previous_end:match.start()]

        next_start = (
            matches[index + 1].start()
            if index + 1 < len(matches)
            else len(text)
        )

        suffix_text = text[match.end():next_start]

        prefix_name = _extract_prefix_name(prefix_text)
        suffix_name = _extract_suffix_name(suffix_text)

        names = []

        for name in (prefix_name, suffix_name):
            if name and name not in names:
                names.append(name)

        if normalized not in number_map:

            entry = {
                "phone_e164": normalized,
                "national_number": normalized[3:],
                "contact_name": names[0] if names else None,
                "contact_names": names.copy(),
                "raw_number": raw_number.strip(),
                "raw_numbers": [raw_number.strip()]
            }

            number_map[normalized] = entry
            results.append(entry)

        else:

            entry = number_map[normalized]

            if raw_number.strip() not in entry["raw_numbers"]:
                entry["raw_numbers"].append(raw_number.strip())

            for name in names:
                if name not in entry["contact_names"]:
                    entry["contact_names"].append(name)

            entry["contact_name"] = (
                entry["contact_names"][0]
                if entry["contact_names"]
                else None
            )

    return results
