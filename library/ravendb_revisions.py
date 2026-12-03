#!/usr/bin/python
"""ravendb_revisions -- Ansible module that configures the revisions policy on a RavenDB database."""

from ansible.module_utils.basic import AnsibleModule
from ansible.module_utils.ravendb_client import request


def seconds_to_hms(secs):
    """Encode seconds as a .NET TimeSpan string: 'hh:mm:ss', or 'd.hh:mm:ss' from one day on
    (TimeSpan.Parse rejects hours over 23, so 30 days must be '30.00:00:00', not '720:00:00')."""
    secs = int(secs)
    days, rest = divmod(secs, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    hms = "%02d:%02d:%02d" % (hours, minutes, seconds)
    return "%d.%s" % (days, hms) if days else hms


def build_simple_body(minimum_revisions):
    """Build a revisions config body with only a Default keeping `minimum_revisions`."""
    return {
        "Default": {
            "MinimumRevisionsToKeep": minimum_revisions,
            "Disabled": False,
        }
    }


def build_per_collection_body(default_keep, default_max_age_secs, collections_config):
    """Build a revisions config body with a Default plus per-collection overrides."""
    default = {
        "MinimumRevisionsToKeep": default_keep,
        "MinimumRevisionAgeToKeep": seconds_to_hms(default_max_age_secs),
        "Disabled": False,
    }

    collections = {}
    for name, cfg in collections_config.items():
        # keep / max_age_secs: None = no limit of that kind (null).  max_age_secs 0 = "00:00:00",
        # as before.  max_delete_upon_update: at most this many revisions deleted per write.
        age = cfg.get("max_age_secs", 0)
        collections[name] = {
            "MinimumRevisionsToKeep": cfg.get("keep"),
            "MinimumRevisionAgeToKeep": None if age is None else seconds_to_hms(age),
            "MaximumRevisionsToDeleteUponDocumentUpdate": cfg.get("max_delete_upon_update"),
            # disabled: writes create no revision and delete none; existing revisions stay
            "Disabled": bool(cfg.get("disabled", False)),
            # deleting a document deletes all its revisions (a revision tombstone for each)
            "PurgeOnDelete": bool(cfg.get("purge_on_delete", False)),
        }

    return {"Default": default, "Collections": collections}


def main():
    module = AnsibleModule(argument_spec=dict(
        target=dict(required=True),
        db_name=dict(required=True),
        ravendb_domain=dict(required=True),
        client_cert=dict(required=True, type="path"),
        ca_cert=dict(required=True, type="path"),
        minimum_revisions=dict(type="int", default=100),
        collections_config=dict(type="dict"),
        default_keep=dict(type="int", default=25),
        default_max_age_secs=dict(type="int", default=21600),
    ))
    p = module.params

    if p["collections_config"]:
        body = build_per_collection_body(
            p["default_keep"],
            p["default_max_age_secs"],
            p["collections_config"],
        )
        summary = (
            "per-collection=%s  Default.MinimumRevisionsToKeep=%d  "
            "Default.MinimumRevisionAgeToKeep=%ds" % (
                list(p["collections_config"]),
                p["default_keep"],
                p["default_max_age_secs"],
            )
        )
    else:
        body = build_simple_body(p["minimum_revisions"])
        summary = "MinimumRevisionsToKeep=%d" % p["minimum_revisions"]

    path = "/databases/%s/admin/revisions/config" % p["db_name"]

    try:
        status, _ = request(
            "POST",
            p["target"], p["ravendb_domain"], path,
            p["client_cert"], p["ca_cert"],
            body=body,
        )
    except Exception as e:
        module.fail_json(msg=str(e))

    if status not in (200, 201, 204):
        module.fail_json(msg="unexpected HTTP status %d (target=%s)"
                             % (status, p["target"]))

    module.exit_json(
        changed=True,
        msg="REVISIONS configured on %s/%s -- %s" % (
            p["target"], p["db_name"], summary),
    )


if __name__ == "__main__":
    main()
