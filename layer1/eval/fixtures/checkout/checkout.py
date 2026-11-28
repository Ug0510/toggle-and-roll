def render_checkout(flags, customer_id):
    """Account IDs are stable across refreshes and devices."""
    return "new-checkout" if flags.enabled("checkout_v2", customer_id, fallback=False) else "classic"
