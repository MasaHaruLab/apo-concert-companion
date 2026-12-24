def test_local_collection_status_does_not_relabel_a_new_job_as_an_old_request():
    from concert_master.serve import CollectionWrite

    class Running:
        def poll(self):
            return None

    control = CollectionWrite()
    control.proc, control.request_id = Running(), "local-collection-new"
    assert control.status("local-collection-old") == {"state": "result_expired", "request_id": "local-collection-old", "run": None}
    assert control.status("local-collection-new")["state"] == "running"


def test_local_server_rejects_foreign_host_and_origin_before_serving_private_api(tmp_path):
    from concert_master.serve import local_request_allowed

    # Synthetic request headers for GET, POST and OPTIONS share this one gate.
    port = 8787
    assert not local_request_allowed("evil.example", None, port)
    assert not local_request_allowed(f"127.0.0.1:{port}", "https://evil.example", port)
    assert not local_request_allowed("evil.example", "https://evil.example", port)
    assert local_request_allowed(f"127.0.0.1:{port}", None, port)
    assert local_request_allowed(f"localhost:{port}", f"http://localhost:{port}", port)
