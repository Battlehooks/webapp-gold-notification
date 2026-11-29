# Deploying to the VPS from GitHub Actions

```
PR           -> ci.yml     (market-data tests, insight compile, frontend lint+build,
                            notification typecheck+tests, deploy.sh syntax)
merge to main-> deploy.yml -> ci.yml again -> "Webapp Gold VPS" environment (approval gate)
             -> join tailnet as tag:ci -> ssh ubuntu@hermes-vps <sha>
             -> scripts/deploy.sh on the VPS
```

`scripts/deploy.sh` fast-forwards the checkout to that exact commit, rebuilds only the
services whose files changed (compose file change = all four), tags the old images
`<project>-<svc>:rollback-<utc stamp>`, waits for `/health`, checks the public site, and
restores the old images and commit if any step fails. Caddy is never restarted by it, and
`services/agent` is not part of compose, so neither is touched.

Manual run on the VPS: `bash scripts/deploy.sh [sha]` (add `DRY_RUN=1` to only print the plan).

## One-time setup

1. **Tailscale** (done): `"tagOwners": {"tag:ci": [...]}` in the policy, and allow
   `tag:ci` -> `hermes-vps:22`. Then create an OAuth client (scope `auth_keys` write,
   tag `tag:ci`) and store its id and secret as the `TS_OAUTH_CLIENT_ID` and
   `TS_OAUTH_SECRET` secrets of the `Webapp Gold VPS` environment.
2. **Deploy key**: generate an ed25519 key pair, put the private half in the
   `DEPLOY_SSH_KEY` secret of the `Webapp Gold VPS` environment, and add the public half to
   `~ubuntu/.ssh/authorized_keys` on the VPS as one line:
   `restrict,command="bash /home/ubuntu/webapp-gold-notification/scripts/deploy.sh" ssh-ed25519 AAAA... gha-deploy`
   The key can then run nothing except the deploy script.
3. **Environment**: in `Webapp Gold VPS` (Settings > Environments) restrict deployment branches to `main` and add
   yourself as a required reviewer if you want to approve each deploy. Remove the reviewer
   rule to make deploys fully automatic.
4. `deploy/vps_known_hosts` pins the VPS host key (checked with strict host-key checking).
   Regenerate it with `ssh-keygen -F 100.104.236.79` if the server is ever reinstalled.

Once port 22 is closed to the public internet (Tailscale only), this is the only way in
for CI.
