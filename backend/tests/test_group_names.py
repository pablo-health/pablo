# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""The group name check: whole words, any case, any script, and the names cleared."""

from __future__ import annotations

from app.groups.names import NameHit, Person, name_hits, replace_name

ANN = Person("p-ann", "Ann", "Lee", "Annie")
BO = Person("p-bo", "Bo", "Park")
ZOE = Person("p-zoe", "Zoë", "Ortiz")


def _names(text: str, *people: Person, cleared: tuple[str, ...] = ()) -> list[str]:
    return [h.name for h in name_hits(text, people, different_person=cleared)]


def test_first_last_and_preferred_in_any_case_in_the_order_they_appear() -> None:
    hits = name_hits("PARK spoke after annie; lee was quiet", [ANN, BO])
    assert hits == [NameHit("Park", "p-bo"), NameHit("Annie", "p-ann"), NameHit("Lee", "p-ann")]


def test_whole_words_only() -> None:
    assert _names("Annabel and Bobby talked to Leeann about parking", ANN, BO) == []
    assert _names("Bo's turn, then (Ann).", ANN, BO) == ["Bo", "Ann"]


def test_unicode_letters_count_as_part_of_a_word() -> None:
    assert _names("Zoëlle shared", ZOE) == []
    assert _names("ZOË shared first", ZOE) == ["Zoë"]
    assert _names("Zoe shared first", ZOE) == []


def test_a_name_said_to_be_someone_else_is_not_a_hit() -> None:
    assert _names("Talked about Bo, a coworker", BO, cleared=("bo",)) == []
    assert _names("Talked about Bo and Park", BO, cleared=("Bo",)) == ["Park"]


def test_a_replaced_name_is_not_found_again_in_the_replacement() -> None:
    member = Person("p-m", "Sam", "Member")
    replaced = replace_name("Agreed with Sam and with SAM again; Samantha too", "Sam")
    assert replaced == "Agreed with a group member and with a group member again; Samantha too"
    assert _names(replaced, member) == []


def test_a_full_name_replaced_one_part_at_a_time_reads_as_one_member() -> None:
    once = replace_name("Comforted Zed Oak after his relapse", "Zed")
    assert replace_name(once, "Oak") == "Comforted a group member after his relapse"


def test_a_two_word_name_matches_across_any_spacing() -> None:
    person = Person("p-m", "Mary Ann", "Cole")
    assert _names("spoke with mary\n ann today", person) == ["Mary Ann"]
    assert _names("Mary Annette", person) == []
