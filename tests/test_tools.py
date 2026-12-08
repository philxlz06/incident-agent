from incident_agent.tools import summarize_prometheus


def ok(result):
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def test_success_is_compacted():
    body = ok([{"metric": {"outcome": "rate_limited"}, "value": [1733600000.0, "0.66666"]}])
    assert summarize_prometheus(body) == {
        "series": [{"labels": {"outcome": "rate_limited"}, "value": 0.6667}],
        "truncated": False,
    }


def test_error_is_returned_not_raised():
    body = {"status": "error", "errorType": "bad_data", "error": "parse error"}
    assert summarize_prometheus(body) == {"error": "parse error"}


def test_nan_becomes_none():
    body = ok([{"metric": {}, "value": [0, "NaN"]}])
    assert summarize_prometheus(body)["series"][0]["value"] is None


def test_too_many_series_are_truncated():
    body = ok([{"metric": {"i": str(i)}, "value": [0, "1"]} for i in range(25)])
    out = summarize_prometheus(body)
    assert len(out["series"]) == 20
    assert out["truncated"] is True