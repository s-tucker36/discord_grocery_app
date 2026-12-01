import pytest

from grocery_sync.parser import parse_line


def item(name, quantity=1, size=None):
    return {"name": name, "quantity": quantity, "size": size}


# Cases requested for this task.
@pytest.mark.parametrize(
    "text, expected",
    [
        ("2 milk", item("milk", 2)),
        ("eggs 5", item("eggs", 5)),
        ("Heavy Cream 32oz", item("Heavy Cream", 1, "32 oz")),
        ("2% milk", item("2% milk")),
        ("7up", item("7up")),
        ("2 heavy cream 32oz", item("heavy cream", 2, "32 oz")),
    ],
)
def test_requested_cases(text, expected):
    assert parse_line(text) == expected


# SPEC.md §3.5 example table.
@pytest.mark.parametrize(
    "text, expected",
    [
        ("milk", item("milk")),
        ("2 milk", item("milk", 2)),
        ("milk 2", item("milk", 2)),
        ("2% milk", item("2% milk")),
        ("2 2% milk 1 gal", item("2% milk", 2, "1 gal")),
        ("7up", item("7up")),
        ("3 7up 2L", item("7up", 3, "2 L")),
        ("500g ground beef", item("ground beef", 1, "500 g")),
        ("2 lb chicken thighs", item("chicken thighs", 1, "2 lb")),
        ("16 fl oz sour cream", item("sour cream", 1, "16 fl oz")),
        ("1.5 L coke", item("coke", 1, "1.5 L")),
        ("eggs 12 ct", item("eggs", 1, "12 ct")),
        ("- Eggs", item("Eggs")),
        ("1. bread", item("bread")),
        ("2024 calendar", item("2024 calendar")),
        ("1 gal", item("gal")),
        ("2", None),
        ("   ", None),
    ],
)
def test_spec_table(text, expected):
    assert parse_line(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        # whitespace
        ("  2   milk  ", item("milk", 2)),
        ("\t2\tmilk", item("milk", 2)),
        ("", None),
        # list markers
        ("* bread", item("bread")),
        ("• bread", item("bread")),
        ("[ ] bread", item("bread")),
        ("[x] bread", item("bread")),
        ("[X] bread", item("bread")),
        ("2) bread", item("bread")),
        ("- 2 bread", item("bread", 2)),
        ("- - bread", item("- bread")),  # only one marker stripped
        ("-", None),
        # sizes: forms, case-insensitivity, normalization
        ("1/2 gallon milk", item("milk", 1, "1/2 gal")),
        ("2 LBS beef", item("beef", 1, "2 lb")),
        ("500 mL water", item("water", 1, "500 ml")),
        ("2l soda", item("soda", 1, "2 L")),
        ("16floz juice", item("juice", 1, "16 fl oz")),
        ("16fl.oz juice", item("juice", 1, "16 fl oz")),
        ("16 FL OZ juice", item("juice", 1, "16 fl oz")),
        ("1 dozen eggs", item("eggs", 1, "1 dozen")),
        ("6 pack beer", item("beer", 1, "6 pk")),
        ("1.5kg flour", item("flour", 1, "1.5 kg")),
        # only first size/count extracted
        ("2 beef 1 kg 3 kg", item("beef 3 kg", 2, "1 kg")),
        ("2 eggs 3", item("eggs 3", 2)),
        # number-ish tokens stay in the name
        ("V8 juice", item("V8 juice")),
        ("A1 sauce", item("A1 sauce")),
        ("3M tape", item("3M tape")),
        ("5-hour energy", item("5-hour energy")),
        ("2x milk", item("2x milk")),
        ("0 apples", item("0 apples")),
        ("1000 napkins", item("1000 napkins")),
        ("999 napkins", item("napkins", 999)),
        # step 6: undo size when name would be empty
        ("2L", item("2L")),
        ("500g 3", item("500g", 3)),
        ("2 2 lb", item("2 lb", 2)),
    ],
)
def test_edge_cases(text, expected):
    assert parse_line(text) == expected


def test_name_truncated_to_100_chars():
    result = parse_line("a" * 150)
    assert result is not None
    assert result["name"] == "a" * 100


def test_truncation_does_not_leave_trailing_space():
    result = parse_line("a" * 99 + " bcd")
    assert result is not None
    assert result["name"] == "a" * 99


def test_original_case_preserved():
    assert parse_line("Organic Whole MILK")["name"] == "Organic Whole MILK"


# --- format_line (§3.1) ------------------------------------------------------

from hypothesis import given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from grocery_sync.parser import format_line  # noqa: E402


@pytest.mark.parametrize(
    "item_, text",
    [
        (item("milk", 2, "1 gal"), "2 1 gal milk"),
        (item("milk"), "milk"),
        (item("eggs 3"), "1 eggs 3"),
        (item("2024 calendar"), "1 2024 calendar"),
        (item("2% milk", 2, "1 gal"), "2 1 gal 2% milk"),
        (item("beef", 1, "2 kg"), "2 kg beef"),
        (item("- eggs"), "1 - eggs"),
        # "2 pack of gum" would read back as size "2 pk"; the quantity moves into the name.
        (item("pack of gum", 2), "pack 2 of gum"),
        (item("g 1000"), "g 1 1000"),
    ],
)
def test_format_line(item_, text):
    assert format_line(item_) == text


SPEC_INPUTS = [
    "milk", "2 milk", "milk 2", "2% milk", "2 2% milk 1 gal", "7up", "3 7up 2L",
    "500g ground beef", "2 lb chicken thighs", "16 fl oz sour cream", "1.5 L coke",
    "eggs 12 ct", "- Eggs", "1. bread", "2024 calendar", "1 gal",
]


@pytest.mark.parametrize("text", SPEC_INPUTS)
def test_round_trip_spec_table(text):
    x = parse_line(text)
    assert parse_line(format_line(x)) == x


_TOKENS = st.sampled_from([
    "milk", "Eggs", "2%", "7up", "V8", "beef", "sour", "cream", "-", "*", "•",
    "[ ]", "[x]", "1.", "2)", "0", "1", "2", "12", "999", "1000", "2024", "007",
    "1.5", "1/2", "500g", "2L", "1.5kg", "16fl.oz", "g", "kg", "L", "l", "lb",
    "lbs", "gal", "fl", "oz", "floz", "ct", "dozen", "pk", "mL", "x",
])


@settings(max_examples=3000, deadline=None)
@given(st.lists(_TOKENS, min_size=1, max_size=7).map(" ".join))
def test_round_trip_property(text):
    x = parse_line(text)
    if x is not None:
        assert parse_line(format_line(x)) == x
