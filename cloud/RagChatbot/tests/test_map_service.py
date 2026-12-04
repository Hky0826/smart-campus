from types import SimpleNamespace
import pytest
from RagChatbot.services import map_service


def _context(*, device_node_id=1, user_id=None, roles=()):
    return SimpleNamespace(device_node_id=device_node_id, user_id=user_id, roles=roles)


def test_destination_text_removes_leading_article():
    assert map_service._destination_text("Where is the cashier?") == "cashier"


def test_cashier_query_matches_stored_label(monkeypatch):
    nodes = (SimpleNamespace(node_id=7, label="Cashier", floorplan_id=5, node_type="OFFICE", accessible=True, allowed_roles=frozenset(), floor=1, building="TTS"),)

    def fake_snapshot(db):
        return map_service.MapSnapshot(nodes)

    def fake_call_microservice(*, destination_node_id, start_node_id, roles):
        return {
            "route_summary": {"destination_label": "Cashier"},
            "instructions": [{"instruction": "Walk to the Cashier."}],
            "visualisation": {},
        }

    monkeypatch.setattr(map_service, "get_map_snapshot", fake_snapshot)
    monkeypatch.setattr(map_service, "_call_route_microservice", fake_call_microservice)

    # Asking "Where is..." states the location and offers directions (without blasting steps)
    locate_result = map_service.calculate_navigation("Where is the cashier?", db=object(), context=_context())
    assert locate_result["navigation_target"]["label"] == "Cashier"
    assert locate_result["navigation_mode"] == "locate"
    assert "Level 1 in TTS" in locate_result["answer"]
    assert "Would you like directions to Cashier?" in locate_result["answer"]
    assert "instructions" not in locate_result

    # Asking for directions returns full turn-by-turn instructions
    dir_result = map_service.calculate_navigation("Directions to the cashier", db=object(), context=_context())
    assert dir_result["navigation_target"]["label"] == "Cashier"
    assert dir_result["navigation_mode"] == "directions"
    assert dir_result["answer"] == "Walk to the Cashier."


def test_toilet_query_returns_washroom_candidates(monkeypatch):
    nodes = (
        SimpleNamespace(node_id=16, label="Men's Washroom", floorplan_id=5, node_type="WASHROOM", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=17, label="Women's Washroom", floorplan_id=5, node_type="WASHROOM", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=18, label="Unisex Washroom", floorplan_id=5, node_type="WASHROOM", accessible=True, allowed_roles=frozenset()),
    )

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))

    result = map_service.calculate_navigation("Where is the toilet?", db=object(), context=_context())

    assert len(result["navigation_target"]["candidates"]) == 3
    assert "these washrooms" in result["answer"]


def test_gendered_washroom_query_selects_one_washroom(monkeypatch):
    nodes = (
        SimpleNamespace(node_id=16, label="Men's Washroom", floorplan_id=5, node_type="WASHROOM", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=17, label="Women's Washroom", floorplan_id=5, node_type="WASHROOM", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=18, label="Unisex Washroom", floorplan_id=5, node_type="WASHROOM", accessible=True, allowed_roles=frozenset()),
    )

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"destination_label": "Men's Washroom"},
        "instructions": [{"instruction": "Walk to Men's Washroom."}],
        "visualisation": {},
    })
    result = map_service.calculate_navigation("men's washroom", db=object(), context=_context())

    assert result["navigation_target"]["label"] == "Men's Washroom"


def test_corridor_nodes_are_not_navigation_destinations(monkeypatch):
    nodes = (SimpleNamespace(node_id=26, label="Corridor", floorplan_id=5, node_type="CORRIDOR", accessible=True, allowed_roles=frozenset()),)

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))

    result = map_service.calculate_navigation("Where is the corridor?", db=object(), context=_context())

    assert result["navigation_target"]["candidates"] == []
    assert "couldn't find a mapped campus destination" in result["answer"]


def test_single_compound_destination_auto_resolves(monkeypatch):
    nodes = (SimpleNamespace(node_id=11, label="Boardroom 1", floorplan_id=5, node_type="HALL", accessible=True, allowed_roles=frozenset(), floor=2, building="TTS"),)

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"start_node_id": 1, "start_label": "Kiosk", "destination_label": "Boardroom 1"},
        "instructions": [{"instruction": "Walk to the Boardroom 1."}],
        "visualisation": {},
    })

    locate = map_service.calculate_navigation("Where is the board room?", db=object(), context=_context())
    assert locate["navigation_target"]["label"] == "Boardroom 1"
    assert "Level 2 in TTS" in locate["answer"]
    assert "Would you like directions to Boardroom 1?" in locate["answer"]

    result = map_service.calculate_navigation("How do I get to the board room?", db=object(), context=_context())
    assert result["navigation_target"]["label"] == "Boardroom 1"
    assert result["route_summary"]["start_label"] == "Kiosk"
    assert "Walk to the Boardroom 1." in result["answer"]


def test_new_catalog_destination_auto_resolves_without_place_alias(monkeypatch):
    nodes = (SimpleNamespace(node_id=91, label="Delta Innovation Lab", floorplan_id=8, node_type="LAB", accessible=True, allowed_roles=frozenset()),)

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"start_node_id": 1, "start_label": "Kiosk", "destination_label": "Delta Innovation Lab"},
        "instructions": [{"instruction": "Walk to the Delta Innovation Lab."}],
        "visualisation": {},
    })

    result = map_service.calculate_navigation("Where is the delta innovation lab?", db=object(), context=_context())

    assert result["navigation_target"]["label"] == "Delta Innovation Lab"


def test_food_query_returns_food_and_cafeteria_candidates(monkeypatch):
    nodes = (
        SimpleNamespace(node_id=31, label="Food Court", floorplan_id=5, node_type="FOOD", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=32, label="Cafeteria", floorplan_id=5, node_type="CAFETERIA", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=33, label="Private Dining", floorplan_id=5, node_type="FOOD", accessible=True, allowed_roles=frozenset({"ADMIN"})),
    )

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    result = map_service.calculate_navigation("Where can I get food?", db=object(), context=_context(roles=()))

    assert [item["label"] for item in result["navigation_target"]["candidates"]] == ["Cafeteria", "Food Court"]
    assert "food destinations" in result["answer"]


def test_stt_filler_and_typo_variations_match_destination(monkeypatch):
    nodes = (SimpleNamespace(node_id=41, label="Cafeteria", floorplan_id=5, node_type="CAFETERIA", accessible=True, allowed_roles=frozenset()),)

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"start_node_id": 1, "start_label": "Kiosk"},
        "instructions": [],
        "visualisation": {},
    })
    result = map_service.calculate_navigation("Can you tell me where is the cafateria please?", db=object(), context=_context())

    assert result["navigation_target"]["label"] == "Cafeteria"


def test_nearest_lift_compares_routes(monkeypatch):
    nodes = (
        SimpleNamespace(node_id=19, label="Elevator", floorplan_id=5, node_type="ELEVATOR", accessible=True, allowed_roles=frozenset()),
        SimpleNamespace(node_id=20, label="Elevator", floorplan_id=6, node_type="ELEVATOR", accessible=True, allowed_roles=frozenset()),
    )

    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))

    def fake_route_call(**kwargs):
        node_id = kwargs["destination_node_id"]
        return {
            "route_summary": {"start_node_id": 1, "start_label": "Kiosk", "total_distance_m": 10 if node_id == 19 else 25},
            "instructions": [{"instruction": f"Walk to Elevator {node_id}."}],
            "visualisation": {},
        }

    monkeypatch.setattr(map_service, "_call_route_microservice", fake_route_call)
    result = map_service.calculate_navigation("where is the nearest lift", db=object(), context=_context())

    assert result["navigation_target"]["node_id"] == 19
    assert result["route_summary"]["total_distance_m"] == 10


def test_unknown_navigation_destination_has_explicit_feedback(monkeypatch):
    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(()))
    result = map_service.calculate_navigation("where is delta lab", db=object(), context=_context())

    assert result["navigation_target"]["candidates"] == []
    assert "couldn't find a mapped campus destination" in result["answer"]


def test_multilingual_chinese_and_malay_navigation_prefixes(monkeypatch):
    nodes = (SimpleNamespace(node_id=91, label="Delta Innovation Lab", floorplan_id=8, node_type="LAB", accessible=True, allowed_roles=frozenset()),)
    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"start_node_id": 1, "start_label": "Kiosk", "destination_label": "Delta Innovation Lab"},
        "instructions": [{"instruction": "Walk to Delta Innovation Lab."}],
        "visualisation": {},
    })

    # Chinese prefix and CJK punctuation tests
    res_zh1 = map_service.calculate_navigation("怎么去 delta lab", db=object(), context=_context())
    assert res_zh1["navigation_target"]["label"] == "Delta Innovation Lab"

    res_zh2 = map_service.calculate_navigation("请问如何去 delta lab", db=object(), context=_context())
    assert res_zh2["navigation_target"]["label"] == "Delta Innovation Lab"

    res_zh3 = map_service.calculate_navigation("delta lab 在哪里", db=object(), context=_context())
    assert res_zh3["navigation_target"]["label"] == "Delta Innovation Lab"

    # Full-width CJK punctuation tests (e.g. ？ U+FF1F)
    res_zh4 = map_service.calculate_navigation("Delta Lab 在哪里？", db=object(), context=_context())
    assert res_zh4["navigation_target"]["label"] == "Delta Innovation Lab"

    res_zh5 = map_service.calculate_navigation("Delta Lab在哪里？", db=object(), context=_context())
    assert res_zh5["navigation_target"]["label"] == "Delta Innovation Lab"

    res_zh6 = map_service.calculate_navigation("请问Delta Lab怎么走？", db=object(), context=_context())
    assert res_zh6["navigation_target"]["label"] == "Delta Innovation Lab"

    # Malay prefix test
    res_ms = map_service.calculate_navigation("macam mana nak pergi ke delta lab", db=object(), context=_context())
    assert res_ms["navigation_target"]["label"] == "Delta Innovation Lab"


def test_semantic_vector_destination_matching_without_regex(monkeypatch):
    # Vector simulation for cross-lingual dense matching
    vec_delta = tuple([1.0] + [0.0] * 3071)
    vec_library = tuple([0.0, 1.0] + [0.0] * 3070)

    node_delta = map_service.GraphNodeSnapshot(
        node_id=91, label="Delta Innovation Lab", floorplan_id=8, x=10.0, y=10.0,
        node_type="LAB", accessible=True, allowed_roles=frozenset(), embedding=vec_delta
    )
    node_library = map_service.GraphNodeSnapshot(
        node_id=92, label="Main Library", floorplan_id=8, x=20.0, y=20.0,
        node_type="ROOM", accessible=True, allowed_roles=frozenset(), embedding=vec_library
    )

    snapshot = map_service.MapSnapshot((node_delta, node_library))
    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: snapshot)
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"start_node_id": 1, "start_label": "Kiosk", "destination_label": "Delta Innovation Lab"},
        "instructions": [{"instruction": "Walk to Delta Innovation Lab."}],
        "visualisation": {},
    })

    # Mock embed_text returning vector close to Delta Lab for Japanese query
    from RagChatbot.embeddings import google_embedding_service
    monkeypatch.setattr(google_embedding_service, "embed_text", lambda query: list(vec_delta))

    # Japanese query with no regex presets
    res_ja = map_service.calculate_navigation("デルタラボへはどう行きますか", db=object(), context=_context())
    assert res_ja["navigation_target"]["label"] == "Delta Innovation Lab"


def test_node_embedding_service_sync(monkeypatch):
    from RagChatbot.services.node_embedding_service import sync_missing_node_embeddings

    class FakeNode:
        def __init__(self, node_id, label):
            self.node_id = node_id
            self.room_label = label
            self.node_type = "LAB"
            self.floorplan = SimpleNamespace(floor_level=2, building=SimpleNamespace(building_name="Block A"))

    class FakeQuery:
        def __init__(self, items):
            self.items = items
        def options(self, *args):
            return self
        def filter(self, *args):
            return self
        def all(self):
            return self.items

    class FakeSession:
        def __init__(self):
            self.added = []
        def query(self, model):
            if getattr(model, "__tablename__", "") == "nodes":
                return FakeQuery([FakeNode(101, "IoT Smart Lab")])
            return FakeQuery([])  # No existing embeddings
        def add(self, obj):
            self.added.append(obj)
        def commit(self):
            pass
        def rollback(self):
            pass

    from RagChatbot.embeddings import google_embedding_service
    monkeypatch.setattr(google_embedding_service, "embed_text", lambda text: [0.1] * 3072)

    fake_db = FakeSession()
    count = sync_missing_node_embeddings(fake_db)
    assert count == 1
    assert len(fake_db.added) == 1
    assert fake_db.added[0].node_id == 101


def test_delta_lab_compound_label_natural_phrasings_and_typos(monkeypatch):
    nodes = (
        SimpleNamespace(node_id=1, label="Reception", floorplan_id=5, node_type="OFFICE", accessible=True, allowed_roles=frozenset(), floor=1, building="TTS"),
        SimpleNamespace(node_id=200, label="ASB Main Entrance", floorplan_id=1, node_type="ENTRANCE", accessible=True, allowed_roles=frozenset(), floor=1, building="ASB"),
        SimpleNamespace(node_id=213, label="Innovation Hub / Delta Lab", floorplan_id=2, node_type="CLASSROOM", accessible=True, allowed_roles=frozenset({"STUDENT", "ADMIN"}), floor=2, building="ASB"),
    )
    monkeypatch.setattr(map_service, "get_map_snapshot", lambda db: map_service.MapSnapshot(nodes))
    monkeypatch.setattr(map_service, "_call_route_microservice", lambda **kwargs: {
        "route_summary": {"start_node_id": kwargs["start_node_id"], "destination_label": "Innovation Hub / Delta Lab"},
        "instructions": [{"instruction": f"Start from {kwargs['start_node_id']} and go to Delta Lab."}],
        "visualisation": {},
    })
    ctx = _context(device_node_id=1, roles=("STUDENT",))

    # All natural "where is" phrasings resolve and return location-first (no route blast)
    for query in (
        "Where is Delta lab?",
        "Where is the Delta Lab located?",
        "Tell me where is the Delta lab.",
        "where's the Delta Lab",
        "你好, 你知道Delta Lab 在哪里吗?",
    ):
        res = map_service.calculate_navigation(query, db=object(), context=ctx)
        assert res["navigation_target"]["label"] == "Innovation Hub / Delta Lab", query
        assert res["navigation_mode"] == "locate", query
        assert "Level 2 in ASB" in res["answer"], query
        assert "instructions" not in res, query

    # ASR errors / typos trigger confirmation suggestion rather than failing
    for typo in ("Where is the dental lab?", "Where is the delta let?", "where is delta lba"):
        res = map_service.calculate_navigation(typo, db=object(), context=ctx)
        assert res.get("confirmation_required") is True, typo
        assert "Innovation Hub / Delta Lab" in res["answer"], typo

    # "reach <dest> from <origin>" resolves origin building ASB and returns directions
    from_asb = map_service.calculate_navigation("How do I reach Delta Lab from ASB?", db=object(), context=ctx)
    assert from_asb["navigation_mode"] == "directions"
    assert from_asb["route_summary"]["start_node_id"] == 200
    assert from_asb["instructions"]

    # Self-location inquiry ("where am I right now")
    self_loc = map_service.calculate_navigation("where am I right now", db=object(), context=ctx)
    assert self_loc["navigation_mode"] == "self_location"
    assert "Reception" in self_loc["answer"]
    assert "Level 1 in TTS" in self_loc["answer"]


