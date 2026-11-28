from spirent_mcp.server import mcp


def test_server_boots():
    assert mcp.name == "spirent-stc"
