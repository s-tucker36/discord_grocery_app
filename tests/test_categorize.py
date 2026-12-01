import pytest

from grocery_sync.categorize import CATEGORIES, categorize


def test_category_list_matches_spec():
    assert CATEGORIES == [
        "Produce", "Dairy", "Meat & Seafood", "Bakery", "Pantry", "Frozen",
        "Beverages", "Snacks", "Household", "Personal Care", "Other",
    ]


@pytest.mark.parametrize(
    "name, category",
    [
        ("milk", "Dairy"),
        ("2% milk", "Dairy"),
        ("eggs", "Dairy"),
        ("Heavy Cream", "Dairy"),
        ("heavy cream", "Dairy"),
        ("sour cream", "Dairy"),
        ("7up", "Beverages"),
        ("coke", "Beverages"),
        ("ground beef", "Meat & Seafood"),
        ("chicken thighs", "Meat & Seafood"),
        ("bananas", "Produce"),
        ("Apples", "Produce"),
        ("tomatoes", "Produce"),
        ("bread", "Bakery"),
        ("flour", "Pantry"),
        ("ice cream", "Frozen"),
        ("frozen peas", "Frozen"),
        ("peanut butter", "Pantry"),
        ("chicken broth", "Pantry"),
        ("ginger ale", "Beverages"),
        ("popcorn", "Snacks"),
        ("paper towels", "Household"),
        ("toothpaste", "Personal Care"),
        ("2024 calendar", "Other"),
        ("", "Other"),
    ],
)
def test_categorize(name, category):
    assert categorize(name) == category


def test_whole_word_matching():
    # "corn" must not match inside "popcorn"; "egg" not inside "eggplant".
    assert categorize("popcorn") == "Snacks"
    assert categorize("eggplant") != "Dairy"


def test_every_result_is_a_known_category():
    for name in ["milk", "zzz", "rice", "soap", "salmon"]:
        assert categorize(name) in CATEGORIES
