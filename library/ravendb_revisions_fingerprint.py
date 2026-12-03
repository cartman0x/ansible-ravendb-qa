#!/usr/bin/python
"""
ravendb_revisions_fingerprint -- per-doc revision fingerprints, plus (optionally) a
read-back of every distinct attachment through the revision that first references it.

For each id: pages through /revisions, returns {count, digest}.  The digest covers each
revision's body version `v` and its attachments' (name, hash, size), in server order --
see module_utils/revision_data.py.  Compare two runs' `fingerprints` to prove nothing
changed.

verify_attachment_content=true: for every distinct (doc, attachment, hash), fetch the
content from the OLDEST revision that references it and check it against the hash in the
metadata and against the deterministic content the loader wrote.  Fails the task on any
mismatch.

verify_change_vectors=true: GET every listed revision again BY ITS CHANGE VECTOR alone
(/revisions?changeVector=..., cv_batch per request).  Listing by id walks a per-document index;
the change-vector read goes through the revisions table's primary key -- the key the revisions
key cleanup moves -- so it shows a revision the server lists but can no longer find by its key.
Does NOT fail the task: returns change_vectors_checked and change_vector_failures (one line per
revision not found, or found with another id / change vector) for the playbook to assert on.

save_change_vectors_to=<file>: write the change vector of every listed revision to that file (on
this machine, one per line) -- e.g. before deleting the documents.
absent_change_vectors_from=[files]: GET every change vector in those files and expect it GONE
(null / 404) -- e.g. after the documents were deleted with purge-on-delete.  Does NOT fail the task:
returns absent_checked and absent_found (one line per change vector the server still has).
`ids` may be empty when only this check is wanted.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.ravendb_client import request
from ansible.module_utils.revision_data import check_revision_attachment, fingerprint


def fetch_revisions(p, doc_id):
    out = []
    start = 0
    while True:
        path = "/databases/%s/revisions?id=%s&start=%d&pageSize=%d" % (
            p["db_name"], quote(doc_id), start, p["page_size"])
        status, body = request("GET", p["target"], p["ravendb_domain"], path,
                               p["client_cert"], p["ca_cert"], timeout=120)
        if status != 200:
            raise RuntimeError("%s: GET revisions start=%d -> HTTP %d" % (doc_id, start, status))
        page = json.loads(body).get("Results") or []
        out.extend(page)
        if len(page) < p["page_size"]:
            return out
        start += p["page_size"]


def oldest_reference_per_attachment(revisions):
    """{(name, hash, size): change vector of the oldest revision referencing it}."""
    refs = {}
    for rev in revisions:  # newest first -> the last one seen is the oldest
        md = rev.get("@metadata") or {}
        for a in md.get("@attachments") or []:
            refs[(a.get("Name"), a.get("Hash"), a.get("Size"))] = md.get("@change-vector")
    return refs



def get_by_change_vectors(p, chunk):
    """GET a batch of revisions by change vector; return the results in order (None = not found)."""
    path = "/databases/%s/revisions?metadataOnly=true&%s" % (
        p["db_name"], "&".join("changeVector=" + quote(cv, safe="") for cv in chunk))
    status, body = request("GET", p["target"], p["ravendb_domain"], path,
                           p["client_cert"], p["ca_cert"], timeout=120)
    if status == 404 and len(chunk) == 1:   # the server answers a single miss with 404
        return [None]
    if status != 200:
        raise RuntimeError("GET revisions by %d change vector(s) -> HTTP %d" % (len(chunk), status))
    results = json.loads(body).get("Results") or []
    if len(results) != len(chunk):
        raise RuntimeError("GET revisions by %d change vectors returned %d results" % (len(chunk), len(results)))
    return results


def check_absent(p, cvs):
    """Expect every change vector in cvs to be gone; return [lines for the ones still found]."""
    batch = max(1, p["cv_batch"])
    chunks = [cvs[i:i + batch] for i in range(0, len(cvs), batch)]
    found = []
    with ThreadPoolExecutor(max_workers=max(1, p["parallel"])) as pool:
        for chunk, results in zip(chunks, pool.map(lambda c: get_by_change_vectors(p, c), chunks)):
            for cv, rev in zip(chunk, results):
                if rev:
                    found.append("%s -> still there, as a revision of %s"
                                 % (cv, ((rev.get("@metadata") or {}).get("@id"))))
    return found


def read_change_vector_files(paths):
    cvs = []
    for path in paths:
        with open(path) as f:
            cvs.extend(line.strip() for line in f if line.strip())
    return cvs


def check_change_vectors(p, doc_id, revisions):
    """GET each revision of doc_id by change vector; return (checked, [failure lines])."""
    cvs = [(r.get("@metadata") or {}).get("@change-vector") for r in revisions]
    failures = ["%s: a listed revision has no @change-vector" % doc_id for cv in cvs if not cv]
    cvs = [cv for cv in cvs if cv]
    batch = max(1, p["cv_batch"])
    for i in range(0, len(cvs), batch):
        chunk = cvs[i:i + batch]
        path = "/databases/%s/revisions?metadataOnly=true&%s" % (
            p["db_name"], "&".join("changeVector=" + quote(cv, safe="") for cv in chunk))
        status, body = request("GET", p["target"], p["ravendb_domain"], path,
                               p["client_cert"], p["ca_cert"], timeout=120)
        if status == 404 and len(chunk) == 1:   # the server answers a single miss with 404
            failures.append("%s %s -> not found (HTTP 404)" % (doc_id, chunk[0]))
            continue
        if status != 200:
            raise RuntimeError("%s: GET revisions by %d change vector(s) -> HTTP %d" % (doc_id, len(chunk), status))
        results = json.loads(body).get("Results") or []
        if len(results) != len(chunk):
            failures.extend("%s %s -> server returned %d results for %d change vectors"
                            % (doc_id, cv, len(results), len(chunk)) for cv in chunk)
            continue
        for cv, rev in zip(chunk, results):   # same order; a miss is null
            md = (rev or {}).get("@metadata") or {}
            if not rev:
                failures.append("%s %s -> not found" % (doc_id, cv))
            elif (md.get("@id") or "").lower() != doc_id.lower():
                failures.append("%s %s -> found under another document: %s" % (doc_id, cv, md.get("@id")))
            elif md.get("@change-vector") != cv:
                failures.append("%s %s -> found with change vector %s" % (doc_id, cv, md.get("@change-vector")))
    return len(cvs), failures


def one_doc(p, doc_id):
    revisions = fetch_revisions(p, doc_id)
    fp = fingerprint(revisions)
    failures = []
    checked = 0
    if p["verify_attachment_content"]:
        for (name, h, size), cv in sorted(oldest_reference_per_attachment(revisions).items()):
            checked += 1
            err = check_revision_attachment(request, p, doc_id, name, h, size, cv, timeout=120)
            if err:
                failures.append(err)
    cv_checked, cv_failures = 0, []
    if p["verify_change_vectors"]:
        cv_checked, cv_failures = check_change_vectors(p, doc_id, revisions)
    if p.get("save_change_vectors_to"):
        fp["change_vectors"] = [(r.get("@metadata") or {}).get("@change-vector") for r in revisions]
    return doc_id, fp, checked, failures, cv_checked, cv_failures


def main():
    module = AnsibleModule(argument_spec=dict(
        target=dict(type="str", required=True),
        db_name=dict(type="str", required=True),
        ids=dict(type="list", elements="str", required=True),
        verify_attachment_content=dict(type="bool", default=False),
        verify_change_vectors=dict(type="bool", default=False),
        cv_batch=dict(type="int", default=50),
        save_change_vectors_to=dict(type="path", default=None),
        absent_change_vectors_from=dict(type="list", elements="path", default=None),
        page_size=dict(type="int", default=1024),
        parallel=dict(type="int", default=8),
        ravendb_domain=dict(type="str", required=True),
        client_cert=dict(type="str", required=True),
        ca_cert=dict(type="str", required=True),
    ), supports_check_mode=True)
    p = module.params
    if not p["ids"] and not p["absent_change_vectors_from"]:
        module.fail_json(msg="ids is empty -- nothing to fingerprint")

    fingerprints, failures, checked = {}, [], 0
    cv_checked, cv_failures = 0, []
    try:
        with ThreadPoolExecutor(max_workers=max(1, p["parallel"])) as pool:
            for doc_id, fp, n, errs, cv_n, cv_errs in pool.map(lambda i: one_doc(p, i), p["ids"]):
                fingerprints[doc_id] = fp
                checked += n
                failures.extend(errs)
                cv_checked += cv_n
                cv_failures.extend(cv_errs)
    except Exception as e:
        module.fail_json(msg=str(e))
    cv_out = dict(change_vectors_checked=cv_checked, change_vector_failures_count=len(cv_failures),
                  change_vector_failures=cv_failures[:50])
    saved = 0
    if p["save_change_vectors_to"]:
        with open(p["save_change_vectors_to"], "w") as f:
            for doc_id in p["ids"]:
                for cv in fingerprints[doc_id].pop("change_vectors"):
                    if cv:
                        f.write(cv + "\n")
                        saved += 1
        cv_out["change_vectors_saved"] = saved
    if p["absent_change_vectors_from"]:
        try:
            absent_cvs = read_change_vector_files(p["absent_change_vectors_from"])
            still = check_absent(p, absent_cvs)
        except Exception as e:
            module.fail_json(msg="absent check: %s" % e)
        cv_out.update(absent_checked=len(absent_cvs), absent_found_count=len(still), absent_found=still[:50])

    total = sum(fp["count"] for fp in fingerprints.values())
    summary = "%d docs, %d revisions" % (len(fingerprints), total)
    if p["verify_attachment_content"]:
        summary += ", %d attachments read back from revisions" % checked
    if p["verify_change_vectors"]:
        summary += ", %d of %d revisions NOT found by change vector" % (len(cv_failures), cv_checked)
    if p["save_change_vectors_to"]:
        summary += ", %d change vectors saved to %s" % (saved, p["save_change_vectors_to"])
    if p["absent_change_vectors_from"]:
        summary += ", %d of %d deleted change vectors STILL found" % (cv_out["absent_found_count"], cv_out["absent_checked"])
    if failures:
        module.fail_json(msg="%d attachment check(s) failed (first 20): %s" % (
            len(failures), failures[:20]), fingerprints=fingerprints, **cv_out)
    module.exit_json(changed=False, msg=summary, fingerprints=fingerprints,
                     total_revisions=total, attachments_checked=checked, **cv_out)


if __name__ == "__main__":
    main()
