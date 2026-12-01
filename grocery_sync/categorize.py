"""Keyword categorizer (SPEC.md §3.3).

`categorize` is a pure, case-insensitive keyword lookup over an ordered table.
The first matching entry wins, so more specific phrases ("ice cream",
"peanut butter", "chicken broth") are listed before the generic words they
contain ("cream", "butter", "chicken").

A keyword matches whole words in the name, with an optional plural "s"/"es"
suffix, so "apple" matches "Apples" but "corn" does not match "popcorn".
"""

from __future__ import annotations

import re

OTHER = "Other"

CATEGORIES: list[str] = [
    "Produce",
    "Dairy",
    "Meat & Seafood",
    "Bakery",
    "Pantry",
    "Frozen",
    "Beverages",
    "Snacks",
    "Household",
    "Personal Care",
    OTHER,
]

# Specific multi-word phrases first, then single words. Order matters.
_KEYWORD_TABLE: list[tuple[str, tuple[str, ...]]] = [
    # --- Specific phrases that would otherwise hit a more generic keyword ---
    ("Frozen", (
        "frozen", "ice cream", "popsicle", "ice pop", "gelato", "sorbet",
        "frozen pizza", "tv dinner", "ice",
    )),
    ("Pantry", (
        "peanut butter", "almond butter", "chicken broth", "beef broth",
        "vegetable broth", "chicken stock", "beef stock", "coconut milk",
        "condensed milk", "evaporated milk", "tomato sauce", "tomato paste",
        "canned tomato", "baking soda", "baking powder", "maple syrup",
        "olive oil", "vegetable oil", "canola oil", "soy sauce", "hot sauce",
        "cream of mushroom", "black pepper",
    )),
    ("Dairy", (
        "heavy cream", "sour cream", "cream cheese", "whipping cream",
        "half and half", "half & half", "cottage cheese", "almond milk",
        "oat milk", "soy milk",
    )),
    ("Beverages", (
        "ginger ale", "root beer", "orange juice", "apple juice",
        "sparkling water", "seltzer", "7up", "sprite", "coke", "pepsi",
        "dr pepper", "gatorade", "kombucha",
    )),
    ("Bakery", (
        "hot dog bun", "hamburger bun", "english muffin",
    )),
    ("Snacks", (
        "granola bar", "trail mix",
    )),
    ("Household", (
        "paper towel", "toilet paper", "dish soap", "dishwasher",
        "laundry", "trash bag", "garbage bag", "aluminum foil", "plastic wrap",
        "zip lock", "ziploc", "sponge", "bleach", "detergent", "cleaner",
        "napkin", "light bulb", "battery", "batteries", "dog food", "cat food",
        "cat litter",
    )),
    ("Personal Care", (
        "hand soap", "body wash", "toothpaste", "toothbrush", "dental floss",
        "floss", "mouthwash", "shampoo", "conditioner", "deodorant", "lotion",
        "sunscreen", "razor", "tampon", "pad", "tissue", "cotton swab",
        "q-tip", "vitamin", "ibuprofen", "tylenol", "advil", "bandaid",
        "band-aid", "soap",
    )),
    # --- Generic single words ---
    ("Dairy", (
        "milk", "cheese", "butter", "yogurt", "yoghurt", "cream", "egg",
        "creamer", "margarine", "kefir", "ghee",
    )),
    ("Meat & Seafood", (
        "chicken", "beef", "pork", "turkey", "ham", "bacon", "sausage",
        "steak", "lamb", "ground beef", "salami", "pepperoni", "hot dog",
        "fish", "salmon", "tuna", "shrimp", "cod", "tilapia", "crab",
        "lobster", "scallop", "meat", "veal", "brisket", "rib", "wing",
        "thigh", "drumstick", "prosciutto", "deli",
    )),
    ("Produce", (
        "apple", "banana", "orange", "lemon", "lime", "grape", "berry",
        "berries", "strawberry", "strawberries", "blueberry", "blueberries",
        "raspberry", "raspberries", "avocado", "tomato", "tomatoes", "potato",
        "potatoes", "onion", "garlic", "ginger", "carrot", "celery", "lettuce",
        "spinach", "kale", "broccoli", "cauliflower", "cucumber", "pepper",
        "zucchini", "squash", "mushroom", "corn", "pear", "peach", "peaches",
        "plum", "melon", "watermelon", "cantaloupe", "pineapple", "mango",
        "cilantro", "parsley", "basil", "herb", "cabbage", "asparagus",
        "bean sprout", "green bean", "scallion", "shallot", "jalapeno",
        "cherry", "cherries", "kiwi", "salad", "fruit", "veggie", "vegetable",
    )),
    ("Bakery", (
        "bread", "bagel", "bun", "roll", "baguette", "croissant", "muffin",
        "tortilla", "pita", "cake", "donut", "doughnut", "pie", "loaf",
        "sourdough", "brioche",
    )),
    ("Beverages", (
        "water", "juice", "soda", "pop", "coffee", "tea", "beer", "wine",
        "lemonade", "cola", "drink", "energy drink",
    )),
    ("Snacks", (
        "chips", "crisps", "cracker", "pretzel", "popcorn", "cookie",
        "candy", "chocolate", "nuts", "almonds", "peanuts", "cashews",
        "snack", "gummy", "gummies", "jerky", "salsa", "dip",
    )),
    ("Pantry", (
        "rice", "pasta", "spaghetti", "noodle", "flour", "sugar", "salt",
        "oil", "vinegar", "cereal", "oats", "oatmeal", "beans", "lentil",
        "soup", "broth", "stock", "sauce", "ketchup", "mustard", "mayo",
        "mayonnaise", "honey", "jam", "jelly", "syrup", "spice", "cinnamon",
        "yeast", "can", "canned", "quinoa", "couscous", "dressing",
    )),
]

# Flatten into an ordered list of (compiled pattern, category).
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(
            rf"(?<![\w]){re.escape(keyword)}(?:s|es)?(?![\w])", re.IGNORECASE
        ),
        category,
    )
    for category, keywords in _KEYWORD_TABLE
    for keyword in keywords
]

assert all(cat in CATEGORIES for cat, _ in _KEYWORD_TABLE)


def categorize(name: str) -> str:
    """Return the category for an item name; 'Other' when nothing matches."""
    for pattern, category in _PATTERNS:
        if pattern.search(name):
            return category
    return OTHER
