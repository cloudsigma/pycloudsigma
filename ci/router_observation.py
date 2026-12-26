"""Pure classification of an already-fetched modern router observation.

This is an empirical readiness hint only; it performs no I/O or authorization.
"""

PACKAGES = {"basic_s": "s", "basic_m": "m", "basic_l": "l"}


def valid_create_request(package, body):
    """Whether an explicit create body names one supported package and integer slot."""
    return (type(package) is str and package in PACKAGES and isinstance(body, dict)
            and body.get("type") == package
            and type(body.get("subscription_id")) is int
            and body["subscription_id"] > 0)


def classify_observation(requested_package, subscription_id, http_status, router):
    """Return applied, pending, or not_ready for a validated owner GET payload."""
    if (type(requested_package) is not str or requested_package not in PACKAGES
            or type(subscription_id) is not int or subscription_id <= 0
            or type(http_status) is not int):
        return "not_ready"
    if http_status == 503:
        if isinstance(router, dict) and router.get("unavailable_reason") == "apply_pending":
            return "pending"
        return "not_ready"
    if http_status != 200 or not isinstance(router, dict):
        return "not_ready"
    if (router.get("type") != "basic" or router.get("package") != requested_package
            or type(router.get("subscription_id")) is not int
            or router["subscription_id"] != subscription_id):
        return "not_ready"
    if ("config_error_code" not in router or "config_error" not in router
            or (router["config_error_code"] is not None
                and (type(router["config_error_code"]) is not str or router["config_error_code"] != ""))
            or (router["config_error"] is not None
                and (type(router["config_error"]) is not str or router["config_error"] != ""))):
        return "pending"
    if "jobs" not in router or not isinstance(router.get("jobs"), list):
        return "not_ready"
    if router["jobs"]:
        return "pending"
    versions = (router.get("desired_configuration_version"),
                router.get("applied_configuration_version"))
    if (router.get("state") != "started" or router.get("status") != "running"
            or router.get("registration_status") != "registered"
            or router.get("config_status") != "in_sync"
            or any(type(value) is not int or value <= 0 for value in versions)
            or versions[0] != versions[1]):
        return "pending"
    return "applied"
