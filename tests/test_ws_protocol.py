from src.services.browser.ws_protocol import GuidRegistry, decide


def _frame(frame_id, method, api_name):
    return {
        "id": frame_id,
        "guid": "?",
        "method": method,
        "metadata": {"apiName": api_name},
    }


def test_registry_learns_types():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    reg.observe({"guid": "c1", "method": "__create__", "params": {"type": "BrowserContext"}})
    assert reg.type_of("b1") == "Browser"
    assert reg.type_of("c1") == "BrowserContext"
    reg.observe({"guid": "c1", "method": "__dispose__"})
    assert reg.type_of("c1") is None


def test_new_context_on_browser_is_rejected():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    d = decide({"id": 1, "guid": "b1", "method": "newContext"}, reg)
    assert d.kind == "reject"
    assert d.error_name == "ProfileBusyError"


def test_new_page_on_browser_is_rejected_but_on_context_allowed():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    reg.observe({"guid": "c1", "method": "__create__", "params": {"type": "BrowserContext"}})
    assert decide({"id": 2, "guid": "b1", "method": "newPage"}, reg).kind == "reject"
    assert decide({"id": 3, "guid": "c1", "method": "newPage"}, reg).kind == "forward"


def test_browser_close_is_forged_success_and_context_close_rejected():
    reg = GuidRegistry()
    reg.observe({"guid": "b1", "method": "__create__", "params": {"type": "Browser"}})
    reg.observe({"guid": "c1", "method": "__create__", "params": {"type": "BrowserContext"}})
    d = decide({"id": 4, "guid": "b1", "method": "close"}, reg)
    assert (d.kind, d.forged_result) == ("forge_success", {})
    assert decide({"id": 5, "guid": "c1", "method": "close"}, reg).kind == "reject"


def test_api_name_is_used_when_guid_unknown():
    reg = GuidRegistry()
    d = decide(
        {"id": 6, "guid": "?", "method": "close", "metadata": {"apiName": "Browser.close"}},
        reg,
    )
    assert d.kind == "forge_success"


def test_page_close_forwards():
    reg = GuidRegistry()
    reg.observe({"guid": "p1", "method": "__create__", "params": {"type": "Page"}})
    assert decide({"id": 7, "guid": "p1", "method": "close"}, reg).kind == "forward"


def test_python_snake_api_names_are_recognized():
    reg = GuidRegistry()
    assert decide(_frame(8, "newPage", "Browser.new_page"), reg).kind == "reject"
    assert decide(_frame(9, "newPage", "BrowserContext.new_page"), reg).kind == "forward"
    assert decide(_frame(10, "newContext", "Browser.new_context"), reg).kind == "reject"
    assert decide(_frame(11, "close", "BrowserContext.close"), reg).kind == "reject"
    assert decide(_frame(12, "close", "Browser.close"), reg).kind == "forge_success"


def test_camel_api_names_are_recognized():
    reg = GuidRegistry()
    assert decide(_frame(13, "newPage", "Browser.newPage"), reg).kind == "reject"
    assert decide(_frame(14, "newPage", "BrowserContext.newPage"), reg).kind == "forward"
    assert decide(_frame(15, "newContext", "Browser.newContext"), reg).kind == "reject"
    assert decide(_frame(16, "close", "BrowserContext.close"), reg).kind == "reject"
    assert decide(_frame(17, "close", "Browser.close"), reg).kind == "forge_success"
