from app.core.matching import CustomerRef, normalize, resolve, similarity

C = [
    CustomerRef(1, "Fərid Məmmədov"),
    CustomerRef(2, "Fərid Əliyev"),
    CustomerRef(3, "Rəşad"),
    CustomerRef(4, "Aysel", aliases=("Aysu",)),
]


def test_normalize():
    assert normalize("Fərid İsmayılov") == "ferid ismayilov"
    assert normalize("  Фарид  ") == "farid"


def test_one_strong_match_is_automatic():
    r = resolve("Rəşad", C)
    assert r.kind == "one" and r.matches[0].customer.id == 3


def test_two_first_names_need_a_choice():
    r = resolve("Fərid", C)
    assert r.kind == "choose"
    assert {m.customer.id for m in r.matches} == {1, 2}


def test_full_name_is_unique():
    r = resolve("Fərid Əliyev", C)
    assert r.kind == "one" and r.matches[0].customer.id == 2


def test_spelling_variants_still_find_the_customer():
    # Ferid / Farid are fuzzy matches: offered for confirmation, never silent
    r = resolve("Rashad", C)
    assert r.kind in ("one", "choose")
    assert r.matches and r.matches[0].customer.id == 3


def test_alias():
    r = resolve("Aysu", C)
    assert r.kind == "one" and r.matches[0].customer.id == 4


def test_unknown():
    assert resolve("Tural", C).kind == "none"


def test_short_prefix_is_not_a_strong_match():
    assert similarity("Fe", "Fərid") < 0.95


def test_fuzzy_single_match_requires_confirmation():
    r = resolve("Ferit", [CustomerRef(1, "Fərid")])
    assert r.kind == "choose" and len(r.matches) == 1
