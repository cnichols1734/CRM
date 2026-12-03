# Password sign-in throttling

Web `POST /login` and agent `POST /api/agent/v1/session` share limits of 10 failed or in-flight attempts per account and 60 per source IP in a five-minute window. Successful sign-ins release their own reservations without clearing previous failures. Email and username aliases use the same account counter. Unknown accounts also receive limits.

Counters live in the existing `client_browse_rate_limits` table. Atomic upserts reserve attempts before password verification, so parallel requests and separate workers cannot bypass the allowance. A window starts with the first reservation. Rejected requests do not extend it. Keys are HMAC digests; the table stores no raw email addresses or IP addresses. Existing expired-counter cleanup also removes these rows.

When a limit is reached, the server returns HTTP 429 with a `Retry-After` header and the remaining wait in the message. Web sign-in renders that message on the login page. The installed AgentFlow app displays the JSON `error` message through its existing error handling. Successful response fields are unchanged. ClientFlow uses separate client authentication routes and needs no change. No companion app release or database migration is required.

On Railway, the source IP comes from the edge-overwritten `X-Real-IP` header through the existing `client_ip()` helper. Outside Railway, forwarded headers are ignored. Keep the app behind Railway's HTTP ingress; private callers are inside that trust boundary. An account limit still applies when an attacker changes IP addresses.

Counter storage failures return HTTP 503 before password authentication. Existing sessions keep working. Check database availability if new sign-ins return 503. Cooldowns expire automatically, without an administrator unlocking the account. Password-recovery routes retain their existing separate limits. MFA and passkeys are outside this change.

Focused regression checks are in `tests/test_agent_account.py`. They cover web/mobile alias sharing, changing IPs, password spraying, spoofed headers outside Railway, expiry, successful sign-ins, concurrent reservations and storage failure.
