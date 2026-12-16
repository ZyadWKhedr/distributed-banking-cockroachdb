from app.dashboard import parse_haproxy, summarize_ranges

def test_range_replica_and_lease_counts_are_distinct():
    rows = [{"range_id": 1, "replicas": [1,2,3], "lease_holder": 1},
            {"range_id": 2, "replicas": [1,2], "lease_holder": 1},
            {"range_id": 1, "replicas": [1,2,3], "lease_holder": 1}]
    result = summarize_ranges(rows)
    assert result["ranges"] == 2
    assert result["replicas_by_node"] == {"1":2,"2":2,"3":1}
    assert result["leaseholders_by_node"] == {"1":2}
    assert result["under_replicated"] == 1

def test_missing_proxy_node_is_unknown_not_down():
    rows = parse_haproxy("# pxname,svname,scur,stot,status,\ncockroach_sql,roach1,2,10,UP,\ncockroach_sql,roach3,0,5,DOWN,\n")
    assert [r["status"] for r in rows] == ["UP","UNKNOWN","DOWN"]
    assert rows[0]["sessions"] == 2
