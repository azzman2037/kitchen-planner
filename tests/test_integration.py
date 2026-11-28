"""End-to-end tests inside a test Home Assistant with a fake Mealie."""
from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.kitchen_planner.const import (
    CONF_DATA_DIR,
    CONF_HORIZON,
    CONF_MEALIE_ENTRY,
    CONF_SERVES,
    DOMAIN,
)

FIXTURE = Path(__file__).parent / "fixtures" / "data"


def _plan() -> list[dict]:
    return [
        {"entry_type": "dinner", "mealplan_date": date(2026, 10, 19), "title": "",
         "recipe": {"slug": "butter-chicken", "name": "Butter Chicken"}},
        {"entry_type": "dinner", "mealplan_date": date(2026, 10, 20), "title": "",
         "recipe": {"slug": "creamy-tuscan-garlic-chicken", "name": "Tuscan Chicken"}},
    ]


async def _setup(hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path,
                 with_data: bool = True) -> MockConfigEntry:
    freezer.move_to("2026-10-17 09:00:00+11:00")
    await hass.config.async_set_time_zone("Australia/Sydney")
    if with_data:
        await hass.async_add_executor_job(shutil.copytree, FIXTURE, tmp_path / "kp")
    mealie = MockConfigEntry(domain="mealie", state=ConfigEntryState.LOADED)
    mealie.add_to_hass(hass)
    hass.data["mealie_calls"] = []

    async def _get_mealplan(call: ServiceCall) -> dict:
        hass.data["mealie_calls"].append(dict(call.data))
        return {"mealplan": _plan()}

    hass.services.async_register("mealie", "get_mealplan", _get_mealplan,
                                 supports_response=SupportsResponse.ONLY)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={
        CONF_MEALIE_ENTRY: mealie.entry_id, CONF_SERVES: 4, CONF_HORIZON: 10,
        CONF_DATA_DIR: str(tmp_path / "kp")})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_config_flow(hass: HomeAssistant) -> None:
    mealie = MockConfigEntry(domain="mealie", state=ConfigEntryState.LOADED)
    mealie.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    ok = await hass.config_entries.flow.async_configure(result["flow_id"], {
        CONF_MEALIE_ENTRY: mealie.entry_id, CONF_SERVES: 4.0, CONF_HORIZON: 10.0,
        CONF_DATA_DIR: " /kitchen_planner/ "})
    assert ok["type"] is FlowResultType.CREATE_ENTRY
    assert ok["data"] == {CONF_MEALIE_ENTRY: mealie.entry_id, CONF_SERVES: 4,
                          CONF_HORIZON: 10, CONF_DATA_DIR: "kitchen_planner"}
    again = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert again["type"] is FlowResultType.ABORT


async def test_entities(hass: HomeAssistant, freezer: FrozenDateTimeFactory,
                        tmp_path: Path) -> None:
    await _setup(hass, freezer, tmp_path)
    call = hass.data["mealie_calls"][0]
    assert (call["start_date"], call["end_date"]) == ("2026-10-19", "2026-10-25")

    dinners = hass.states.get("sensor.kitchen_planner_dinners_planned")
    assert dinners.state == "2"
    assert [d["name"] for d in dinners.attributes["days"]] == ["Butter Chicken", "Tuscan Chicken"]

    total = hass.states.get("sensor.kitchen_planner_estimated_total")
    assert float(total.state) > 4.65
    assert total.attributes["unit_of_measurement"] == "AUD"
    assert hass.states.get("sensor.kitchen_planner_staples_due").state == "1"
    left = hass.states.get("sensor.kitchen_planner_leftovers")
    assert "cream_thickened" in {i["canonical"] for i in left.attributes["items"]}

    items = await hass.services.async_call(
        "todo", "get_items", {"entity_id": "todo.kitchen_planner_coles_order"},
        blocking=True, return_response=True)
    summaries = [i["summary"] for i in items["todo.kitchen_planner_coles_order"]["items"]]
    assert any("cream" in s.lower() for s in summaries)
    assert any("Milk" in s for s in summaries)


async def test_todo_ticks_and_manual_items_survive_refresh(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    await _setup(hass, freezer, tmp_path)
    eid = "todo.kitchen_planner_coles_order"

    async def _items() -> list[dict]:
        r = await hass.services.async_call("todo", "get_items", {"entity_id": eid},
                                           blocking=True, return_response=True)
        return r[eid]["items"]

    cream = next(i for i in await _items() if "cream" in i["summary"].lower())
    await hass.services.async_call("todo", "update_item",
                                   {"entity_id": eid, "item": cream["uid"], "status": "completed"},
                                   blocking=True)
    await hass.services.async_call("todo", "add_item",
                                   {"entity_id": eid, "item": "Birthday candles"}, blocking=True)
    milk = next(i for i in await _items() if "Milk" in i["summary"])
    await hass.services.async_call("todo", "remove_item",
                                   {"entity_id": eid, "item": milk["uid"]}, blocking=True)

    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.kitchen_planner_refresh"}, blocking=True)
    await hass.async_block_till_done()

    after = {i["summary"]: i for i in await _items()}
    assert after[cream["summary"]]["status"] == "completed"
    assert after["Birthday candles"]["status"] == "needs_action"
    assert milk["summary"] not in after
    assert len(hass.data["mealie_calls"]) >= 2


async def test_missing_data_leaves_entities_unavailable(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    entry = await _setup(hass, freezer, tmp_path, with_data=False)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.kitchen_planner_dinners_planned").state == "unavailable"
    assert hass.states.get("button.kitchen_planner_refresh").state != "unavailable"


async def test_import_file_writes_backs_up_and_refreshes(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    import base64
    import gzip
    import json as _json

    import pytest
    from homeassistant.exceptions import ServiceValidationError

    await _setup(hass, freezer, tmp_path)
    folder = tmp_path / "kp"
    before = (folder / "pantry-state.json").read_text()
    new = {"cream_thickened": {"on_hand": {"qty": 300, "unit": "ml"}}}
    payload = base64.b64encode(gzip.compress(_json.dumps(new).encode())).decode()

    resp = await hass.services.async_call(
        DOMAIN, "import_file", {"filename": "pantry-state.json", "data": payload},
        blocking=True, return_response=True)
    await hass.async_block_till_done()
    assert resp["entries"] == 1
    assert _json.loads((folder / "pantry-state.json").read_text()) == new
    assert (folder / resp["backup"]).read_text() == before

    # 300 mL now on hand covers the week's 350 mL down to 50 mL.
    left = hass.states.get("sensor.kitchen_planner_leftovers")
    assert left is not None

    with pytest.raises(ServiceValidationError, match="not a planner data file"):
        await hass.services.async_call(
            DOMAIN, "import_file", {"filename": "../secrets.yaml", "data": payload},
            blocking=True, return_response=True)
    with pytest.raises(ServiceValidationError, match="gzip"):
        await hass.services.async_call(
            DOMAIN, "import_file", {"filename": "recipes.json", "data": "not-base64!"},
            blocking=True, return_response=True)
    assert (folder / "recipes.json").exists()


async def test_have_switch_reduces_list_and_expires(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    import json as _json

    await _setup(hass, freezer, tmp_path)
    sw = "switch.kitchen_planner_have_thickened_cream"
    assert hass.states.get(sw).state == "off"

    async def _cream_line() -> str:
        r = await hass.services.async_call(
            "todo", "get_items", {"entity_id": "todo.kitchen_planner_coles_order"},
            blocking=True, return_response=True)
        return next(i for i in r["todo.kitchen_planner_coles_order"]["items"]
                    if i["uid"] == "kp:cream_thickened")["description"]

    assert "(150 ml)" in await _cream_line()

    await hass.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(sw).state == "on"
    pantry = _json.loads((tmp_path / "kp" / "pantry-state.json").read_text())
    assert pantry["cream_thickened"]["on_hand"] == {
        "qty": 300.0, "unit": "ml", "until": "2026-10-25",
        "added": "2026-10-17", "source": "dashboard"}
    assert (tmp_path / "kp" / "pantry-state.json.bak").exists()
    house = hass.states.get("sensor.kitchen_planner_in_the_house")
    assert house.state == "1"
    assert house.attributes["have"][0]["amount"] == "300 ml"

    await hass.services.async_call("switch", "turn_off", {"entity_id": sw}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get(sw).state == "off"
    assert "cream_thickened" not in _json.loads(
        (tmp_path / "kp" / "pantry-state.json").read_text())


async def test_weekly_spend_and_aisles(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    await _setup(hass, freezer, tmp_path)
    total = hass.states.get("sensor.kitchen_planner_estimated_total")
    assert "dairy, eggs & fridge" in total.attributes["aisles"]
    spend = hass.states.get("sensor.kitchen_planner_weekly_spend")
    assert spend.state == "unknown"  # fixture orders carry no trolley_total
    assert spend.attributes["history"] == []


async def test_line_aisles_cover_every_order_line(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    await _setup(hass, freezer, tmp_path)
    la = hass.states.get("sensor.kitchen_planner_estimated_total").attributes["line_aisles"]
    r = await hass.services.async_call(
        "todo", "get_items", {"entity_id": "todo.kitchen_planner_coles_order"},
        blocking=True, return_response=True)
    uids = {i["uid"] for i in r["todo.kitchen_planner_coles_order"]["items"]}
    assert uids == set(la)
    assert la["kp:cream_thickened"] == "dairy, eggs & fridge"


async def test_placed_order_shows_as_ordered(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    import json as _json

    entry = await _setup(hass, freezer, tmp_path)
    folder = tmp_path / "kp"
    orders = _json.loads((folder / "orders.json").read_text())
    orders.append({"source": "coles-order-email-282559396", "date": "2026-10-17",
                   "trolley_total": 266.58, "items": [
                       {"product": "Coles Thickened Cream", "category": "dairy, eggs & fridge",
                        "ordered": 1, "qty": 1, "total_price": 3.2,
                        "canonical": "cream_thickened"}]})
    (folder / "orders.json").write_text(_json.dumps(orders))
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await hass.async_block_till_done()

    total = hass.states.get("sensor.kitchen_planner_estimated_total")
    assert float(total.state) == 266.58
    assert total.attributes["ordered"] is True
    assert total.attributes["order"]["number"] == "282559396"
    assert hass.states.get("sensor.kitchen_planner_staples_due").state == "0"
    r = await hass.services.async_call(
        "todo", "get_items", {"entity_id": "todo.kitchen_planner_coles_order"},
        blocking=True, return_response=True)
    items = r["todo.kitchen_planner_coles_order"]["items"]
    assert [(i["summary"], i["status"]) for i in items] == [("Coles Thickened Cream x1", "completed")]
    assert entry is not None


async def test_week_select_switches_week_and_keeps_ticks(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    await _setup(hass, freezer, tmp_path)
    sel = hass.states.get("select.kitchen_planner_week")
    assert sel.state == "next_week"
    assert sel.attributes["weeks"]["this_week"] == "2026-10-12"
    eid = "todo.kitchen_planner_coles_order"

    async def _items() -> list[dict]:
        r = await hass.services.async_call("todo", "get_items", {"entity_id": eid},
                                           blocking=True, return_response=True)
        return r[eid]["items"]

    cream = next(i for i in await _items() if "cream" in i["summary"].lower())
    await hass.services.async_call("todo", "update_item",
                                   {"entity_id": eid, "item": cream["uid"], "status": "completed"},
                                   blocking=True)
    await hass.services.async_call("todo", "add_item",
                                   {"entity_id": eid, "item": "Birthday candles"}, blocking=True)

    await hass.services.async_call("select", "select_option",
                                   {"entity_id": "select.kitchen_planner_week",
                                    "option": "in_2_weeks"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("select.kitchen_planner_week").state == "in_2_weeks"
    call = hass.data["mealie_calls"][-1]
    assert (call["start_date"], call["end_date"]) == ("2026-10-26", "2026-11-01")
    dinners = hass.states.get("sensor.kitchen_planner_dinners_planned")
    assert dinners.attributes["week_start"] == "2026-10-26"
    assert dinners.attributes["week"] == "in_2_weeks"
    assert dinners.state == "0"  # the fake plan only has 19-20 Oct
    summaries = [i["summary"] for i in await _items()]
    assert "Birthday candles" in summaries  # hand-added items belong to no week

    await hass.services.async_call("select", "select_option",
                                   {"entity_id": "select.kitchen_planner_week",
                                    "option": "next_week"}, blocking=True)
    await hass.async_block_till_done()
    back = {i["uid"]: i for i in await _items()}
    assert back[cream["uid"]]["status"] == "completed"  # the tick came back with its week


async def test_have_switch_lasts_to_the_later_week(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    import json as _json

    await _setup(hass, freezer, tmp_path)
    await hass.services.async_call("select", "select_option",
                                   {"entity_id": "select.kitchen_planner_week",
                                    "option": "this_week"}, blocking=True)
    await hass.services.async_call("switch", "turn_on",
                                   {"entity_id": "switch.kitchen_planner_have_thickened_cream"},
                                   blocking=True)
    pantry = _json.loads((tmp_path / "kp" / "pantry-state.json").read_text())
    assert pantry["cream_thickened"]["on_hand"]["until"] == "2026-10-25"


async def test_stock_sensor_and_correction(
        hass: HomeAssistant, freezer: FrozenDateTimeFactory, tmp_path: Path) -> None:
    import json as _json

    await _setup(hass, freezer, tmp_path)
    stock = hass.states.get("sensor.kitchen_planner_stock")
    # Milk is bought weekly, last on 11 Oct: one day left on Saturday 17 Oct.
    assert stock.state == "1"
    milk = stock.attributes["items"][0]
    assert (milk["canonical"], milk["days_left"], milk["level"]) == ("milk", 1, "low")
    assert milk["running_low"] is True
    assert stock.attributes["next_shop"] == "2026-10-18"

    await hass.services.async_call(DOMAIN, "set_stock",
                                   {"canonical": "milk", "level": "plenty"}, blocking=True)
    await hass.async_block_till_done()
    pantry = _json.loads((tmp_path / "kp" / "pantry-state.json").read_text())
    assert pantry["milk"]["stock"] == {"level": "plenty", "set": "2026-10-17"}
    stock = hass.states.get("sensor.kitchen_planner_stock")
    assert stock.state == "0"
    milk = stock.attributes["items"][0]
    assert (milk["days_left"], milk["level"], milk["corrected"]) == (7, "plenty", "plenty")

    await hass.services.async_call(DOMAIN, "clear_stock", {"canonical": "milk"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.kitchen_planner_stock").state == "1"
