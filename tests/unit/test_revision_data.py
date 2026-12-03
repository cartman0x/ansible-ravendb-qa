"""
Tests for module_utils/revision_data.py and library/ravendb_revisions_fingerprint.py.

The loader and the verifier both derive data from revision_data, so these pin down:
  * the write plan (where attachments land, how many revisions a doc ends up with),
  * attachment content/hash (hash must match RavenDB's base64 BLAKE2b-256),
  * the fingerprint (sensitive to every field we promise to protect, blind to storage details),
  * the verifier's attachment read-back (catches wrong content and wrong hash).
"""

import json

import revision_data as rd
import ravendb_revisions_fingerprint as fpmod


# ----- write plan / expected counts ------------------------------------------------------------

def test_plan_without_attachments_is_one_run():
    assert rd.write_plan(10) == [("puts", 1, 10)]
    assert rd.write_plan(10, att_every=3, with_attachments=False) == [("puts", 1, 10)]


def test_plan_places_attachment_after_every_nth_revision():
    assert rd.write_plan(7, att_every=3, with_attachments=True) == [
        ("puts", 1, 3), ("att", 3), ("puts", 4, 6), ("att", 6), ("puts", 7, 7)]


def test_plan_ending_on_an_attachment_has_no_empty_tail():
    assert rd.write_plan(6, att_every=3, with_attachments=True) == [
        ("puts", 1, 3), ("att", 3), ("puts", 4, 6), ("att", 6)]


def test_plan_covers_every_revision_exactly_once():
    plan = rd.write_plan(1000, att_every=7, with_attachments=True)
    written = [v for s in plan if s[0] == "puts" for v in range(s[1], s[2] + 1)]
    assert written == list(range(1, 1001))


def test_expected_revisions_counts_attachment_revisions_and_keep():
    assert rd.expected_revisions(200) == 200
    assert rd.expected_revisions(200, 20, True) == 210
    assert rd.expected_revisions(200, 20, False) == 200
    assert rd.expected_revisions(5000, 500, True, keep=3) == 3


# ----- grouping docs into requests ---------------------------------------------------------------

def test_group_size_shares_requests_only_for_small_docs():
    assert rd.group_size(4, 1000) == 250
    assert rd.group_size(200, 1000) == 5
    assert rd.group_size(3_000_000, 1000) == 1
    assert rd.group_size(1000, 1000) == 1


def test_doc_groups_cover_every_doc_once_and_never_mix_attachment_docs():
    groups = rd.doc_groups(docs=1003, att_docs=7, size=250)
    covered = [n for lo, hi in groups for n in range(lo, hi)]
    assert covered == list(range(1003))
    assert all(hi - lo <= 250 for lo, hi in groups)
    assert all(hi <= 7 or lo >= 7 for lo, hi in groups)  # no group straddles the split
    assert groups[0] == (0, 7)


def test_doc_groups_edge_cases():
    assert rd.doc_groups(5, 0, 2) == [(0, 2), (2, 4), (4, 5)]
    assert rd.doc_groups(5, 5, 10) == [(0, 5)]
    assert rd.doc_groups(5, 99, 10) == [(0, 5)]


# ----- attachment content ------------------------------------------------------------------------

def test_attachment_bytes_exact_size_and_distinct():
    a = rd.attachment_bytes("att/1", "att-20", 4096)
    assert len(a) == 4096
    assert a != rd.attachment_bytes("att/1", "att-40", 4096)
    assert a != rd.attachment_bytes("att/2", "att-20", 4096)
    assert a == rd.attachment_bytes("att/1", "att-20", 4096)


def test_attachment_hash_matches_ravendb():
    # Hash RavenDB reported for an 8-byte attachment "blob-one" (probed on a live server).
    assert rd.attachment_hash(b"blob-one") == "7R7N+eW6uNW1B/YGEcnKqm5flq4RszJgPGc9R788iNk="


# ----- fingerprint -------------------------------------------------------------------------------

def rev(v, atts=(), cv="A:1-x", etag=1):
    md = {"@change-vector": cv, "@etag": etag}
    if atts:
        md["@attachments"] = [{"Name": n, "Hash": h, "Size": s, "ContentType": ""} for n, h, s in atts]
    return {"v": v, "@metadata": md}


def test_fingerprint_ignores_change_vector_and_etag():
    a = rd.fingerprint([rev(2, cv="A:2-x", etag=2), rev(1)])
    b = rd.fingerprint([rev(2, cv="B:9-y", etag=77), rev(1, cv="B:8-y", etag=76)])
    assert a == b


def test_fingerprint_ignores_attachment_list_order():
    a = rd.fingerprint([rev(1, [("x", "h1", 1), ("y", "h2", 2)])])
    b = rd.fingerprint([rev(1, [("y", "h2", 2), ("x", "h1", 1)])])
    assert a == b


def test_fingerprint_detects_every_protected_change():
    base = [rev(3, [("att-2", "h", 10)]), rev(2, [("att-2", "h", 10)]), rev(1)]
    fp = rd.fingerprint(base)
    assert rd.fingerprint(base[:-1]) != fp                                          # lost revision
    assert rd.fingerprint(base + [rev(1)]) != fp                                    # duplicated
    assert rd.fingerprint([base[1], base[0], base[2]]) != fp                        # reordered
    assert rd.fingerprint([rev(9, [("att-2", "h", 10)])] + base[1:]) != fp          # body changed
    assert rd.fingerprint([rev(3)] + base[1:]) != fp                                # attachment dropped
    assert rd.fingerprint([rev(3, [("att-2", "OTHER", 10)])] + base[1:]) != fp      # hash changed
    assert rd.fingerprint([rev(3, [("att-2", "h", 11)])] + base[1:]) != fp          # size changed


# ----- verifier: attachment read-back --------------------------------------------------------------

P = {"db_name": "db", "target": "1a", "ravendb_domain": "d", "client_cert": "c", "ca_cert": "a",
     "page_size": 2, "verify_attachment_content": True, "verify_change_vectors": False, "cv_batch": 50}


def fake_server(monkeypatch, revisions, content):
    """revisions: newest first.  content: {(doc_id, name, cv): bytes}."""
    calls = []

    def request(method, target, domain, path, cert, ca, body=None, timeout=30, **kw):
        calls.append((method, path, body))
        if method == "GET":
            start = int(path.split("start=")[1].split("&")[0])
            return 200, json.dumps({"Results": revisions[start:start + P["page_size"]]}).encode()
        doc_id = path.split("id=")[1].split("&")[0].replace("%2F", "/")
        name = path.split("name=")[1]
        data = content.get((doc_id, name, body["ChangeVector"]))
        return (200, data) if data is not None else (404, b"")

    monkeypatch.setattr(fpmod, "request", request)
    return calls


def good_doc(doc_id="att/0"):
    data = rd.attachment_bytes(doc_id, "att-2", 10)
    h = rd.attachment_hash(data)
    revisions = [rev(3, [("att-2", h, 10)], cv="cv3"), rev(2, [("att-2", h, 10)], cv="cv2"),
                 rev(2, cv="cv2a"), rev(1, cv="cv1")]
    return revisions, {(doc_id, "att-2", "cv2"): data}


def test_verifier_pages_and_reads_attachment_from_oldest_revision(monkeypatch):
    revisions, content = good_doc()
    calls = fake_server(monkeypatch, revisions, content)
    doc_id, fp, checked, failures, cv_checked, _ = fpmod.one_doc(P, "att/0")
    assert fp == rd.fingerprint(revisions)
    assert fp["count"] == 4
    assert (checked, failures, cv_checked) == (1, [], 0)  # change vectors not checked unless asked
    gets = [c for c in calls if c[0] == "GET"]
    assert len(gets) == 3  # pages of 2: [2, 2, 0]
    posts = [c for c in calls if c[0] == "POST"]
    assert posts[0][2] == {"Type": "Revision", "ChangeVector": "cv2"}


def test_verifier_reports_content_that_does_not_match_the_hash(monkeypatch):
    revisions, content = good_doc()
    content[("att/0", "att-2", "cv2")] = b"x" * 10
    fake_server(monkeypatch, revisions, content)
    _, _, checked, failures, _, _ = fpmod.one_doc(P, "att/0")
    assert checked == 1 and len(failures) == 1 and "metadata hash" in failures[0]


# ----- verifier: every revision read back by change vector -------------------------------------

from urllib.parse import parse_qs, urlsplit

CVP = dict(P, verify_attachment_content=False, verify_change_vectors=True, cv_batch=2)


def cv_server(monkeypatch, revisions, by_cv):
    """Lists `revisions` by id; answers ?changeVector= from by_cv {cv: revision or None}, like
    RavenDB: in request order, null for a miss, but HTTP 404 when a single change vector misses."""
    calls = []

    def request(method, target, domain, path, cert, ca, body=None, timeout=30, **kw):
        q = parse_qs(urlsplit(path).query)
        if "changeVector" in q:
            cvs = q["changeVector"]
            calls.append(cvs)
            assert q.get("metadataOnly") == ["true"]
            found = [by_cv.get(cv) for cv in cvs]
            if len(cvs) == 1 and found[0] is None:
                return 404, b""
            return 200, json.dumps({"Results": found}).encode()
        start = int(q["start"][0])
        return 200, json.dumps({"Results": revisions[start:start + CVP["page_size"]]}).encode()

    monkeypatch.setattr(fpmod, "request", request)
    return calls


def as_found(doc_id, r):
    return {"v": r["v"], "@metadata": dict(r["@metadata"], **{"@id": doc_id})}


def test_change_vectors_all_found_in_batches(monkeypatch):
    revisions = [rev(3, cv="A:3-x, B:1-y"), rev(2, cv="A:2-x"), rev(1, cv="A:1-x")]
    calls = cv_server(monkeypatch, revisions, {r["@metadata"]["@change-vector"]: as_found("Users/1", r) for r in revisions})
    _, _, _, _, cv_checked, cv_failures = fpmod.one_doc(CVP, "users/1")   # id compared case-insensitively
    assert (cv_checked, cv_failures) == (3, [])
    assert calls == [["A:3-x, B:1-y", "A:2-x"], ["A:1-x"]]   # cv_batch=2; commas/spaces survive the URL


def test_change_vectors_report_every_kind_of_miss(monkeypatch):
    revisions = [rev(4, cv="cv4"), rev(3, cv="cv3"), rev(2, cv="cv2"), rev(1, cv="cv1"), rev(0, cv="cv0")]
    other = as_found("users/2", revisions[1])
    renamed = as_found("users/1", revisions[2])
    renamed["@metadata"]["@change-vector"] = "cv2-other"
    by_cv = {"cv4": None, "cv3": other, "cv2": renamed, "cv1": as_found("users/1", revisions[3]), "cv0": None}
    cv_server(monkeypatch, revisions, by_cv)
    _, _, _, _, cv_checked, cv_failures = fpmod.one_doc(CVP, "users/1")
    assert cv_checked == 5
    assert cv_failures == [
        "users/1 cv4 -> not found",                                   # null inside a batch
        "users/1 cv3 -> found under another document: users/2",
        "users/1 cv2 -> found with change vector cv2-other",
        "users/1 cv0 -> not found (HTTP 404)",                         # single-cv batch: 404
    ]


def test_change_vectors_server_error_fails_loudly(monkeypatch):
    def request(method, target, domain, path, cert, ca, body=None, timeout=30, **kw):
        if "changeVector=" in path:
            return 500, b"boom"
        return 200, json.dumps({"Results": [rev(1, cv="cv1")]}).encode()
    monkeypatch.setattr(fpmod, "request", request)
    try:
        fpmod.one_doc(CVP, "users/1")
    except RuntimeError as e:
        assert "HTTP 500" in str(e)
    else:
        raise AssertionError("an HTTP 500 must not count as found or missing")


def test_save_change_vectors_keeps_them_on_the_fingerprint_until_main_writes_them(monkeypatch):
    revisions = [rev(2, cv="A:2-x"), rev(1, cv="A:1-x")]
    cv_server(monkeypatch, revisions, {})
    p = dict(CVP, verify_change_vectors=False, save_change_vectors_to="/unused")
    _, fp, _, _, _, _ = fpmod.one_doc(p, "users/1")
    assert fp["change_vectors"] == ["A:2-x", "A:1-x"]
    _, fp, _, _, _, _ = fpmod.one_doc(dict(p, save_change_vectors_to=None), "users/1")
    assert "change_vectors" not in fp      # only when asked: the fingerprint itself is unchanged


def test_absent_reports_only_change_vectors_still_found(monkeypatch):
    still = as_found("users/1", rev(1, cv="cv-kept"))
    calls = cv_server(monkeypatch, [], {"cv-kept": still})
    found = fpmod.check_absent(dict(CVP, parallel=2), ["cv-gone1", "cv-kept", "cv-gone2"])
    assert found == ["cv-kept -> still there, as a revision of users/1"]
    assert sorted(map(len, calls)) == [1, 2]            # cv_batch=2: [gone1, kept], [gone2]


def test_absent_single_miss_is_a_404_not_an_error(monkeypatch):
    cv_server(monkeypatch, [], {})
    assert fpmod.check_absent(dict(CVP, parallel=1), ["cv-gone"]) == []


def test_read_change_vector_files_skips_blank_lines(tmp_path):
    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("A:1-x\n\nA:2-x\n")
    b.write_text("B:1-y")
    assert fpmod.read_change_vector_files([str(a), str(b)]) == ["A:1-x", "A:2-x", "B:1-y"]


def test_revisions_config_purge_on_delete_per_collection():
    import ravendb_revisions as rv
    body = rv.build_per_collection_body(100, 0, {
        "Purge": {"keep": 5, "max_age_secs": 0, "purge_on_delete": True},
        "Other": {"keep": 3, "max_age_secs": 60}})
    assert body["Collections"]["Purge"]["PurgeOnDelete"] is True
    assert body["Collections"]["Other"]["PurgeOnDelete"] is False   # off unless asked
    assert "PurgeOnDelete" not in body["Default"]


def test_revisions_config_every_per_collection_setting():
    import ravendb_revisions as rv
    body = rv.build_per_collection_body(5, 0, {
        "AgeOnly": {"keep": None, "max_age_secs": 1},
        "Capped": {"keep": 3, "max_age_secs": None, "max_delete_upon_update": 10},
        "Off": {"keep": 20, "max_age_secs": 0, "disabled": True},
        "Plain": {"keep": 7, "max_age_secs": 60}})
    c = body["Collections"]
    assert (c["AgeOnly"]["MinimumRevisionsToKeep"], c["AgeOnly"]["MinimumRevisionAgeToKeep"]) == (None, "00:00:01")
    assert (c["Capped"]["MinimumRevisionAgeToKeep"], c["Capped"]["MaximumRevisionsToDeleteUponDocumentUpdate"]) == (None, 10)
    assert c["Off"]["Disabled"] is True
    # what callers that pass only keep + max_age_secs got before: unchanged
    assert c["Plain"] == {"MinimumRevisionsToKeep": 7, "MinimumRevisionAgeToKeep": "00:01:00",
                          "MaximumRevisionsToDeleteUponDocumentUpdate": None, "Disabled": False, "PurgeOnDelete": False}


def test_seconds_to_hms_uses_days_from_one_day_on():
    import ravendb_revisions as rv
    assert rv.seconds_to_hms(21600) == "06:00:00"
    assert rv.seconds_to_hms(86399) == "23:59:59"
    assert rv.seconds_to_hms(86400) == "1.00:00:00"
    assert rv.seconds_to_hms(30 * 86400 + 61) == "30.00:01:01"   # not "720:01:01": .NET rejects it


# --- check_revision_attachment: the one attachment read-back check both verifier modules use ---

_P = {"db_name": "db 1", "target": "1a", "ravendb_domain": "d", "client_cert": "c", "ca_cert": "a"}


def _reader(status, data, calls):
    def request(method, target, domain, path, cert, ca, body=None, timeout=None):
        calls.append((method, path, body, timeout))
        return status, data
    return request


def test_check_revision_attachment_ok_and_request_shape():
    data = rd.attachment_bytes("big/0", "att-1", 40)
    calls = []
    assert rd.check_revision_attachment(_reader(200, data, calls), _P, "big/0", "att-1",
                                        rd.attachment_hash(data), 40, "cv1", timeout=77) is None
    method, path, body, timeout = calls[0]
    assert method == "POST" and timeout == 77
    assert path == "/databases/db%201/attachments?id=big/0&name=att-1"
    assert body == {"Type": "Revision", "ChangeVector": "cv1"}


def test_check_revision_attachment_reports_each_kind_of_failure():
    data = rd.attachment_bytes("big/0", "att-1", 40)
    good = rd.attachment_hash(data)
    err = rd.check_revision_attachment(_reader(404, b"", []), _P, "big/0", "att-1", good, 40, "cv1", 5)
    assert "HTTP 404" in err and "cv1" in err
    err = rd.check_revision_attachment(_reader(200, data, []), _P, "big/0", "att-1", "other", 40, "cv1", 5)
    assert "content hash" in err
    wrong = b"x" * 40
    err = rd.check_revision_attachment(_reader(200, wrong, []), _P, "big/0", "att-1",
                                       rd.attachment_hash(wrong), 40, "cv1", 5)
    assert "differs from what the loader wrote" in err
