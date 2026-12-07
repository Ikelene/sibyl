# Using your Claude / ChatGPT subscription as a model

Sibyl can ask the **Claude Code** and **Codex** command line tools instead of an API, so a Claude or ChatGPT
subscription works as a model in any chain. Both run headless with every tool switched off: they only answer.

> Using a subscription through a bot may go against the provider's terms, and the account could be flagged or
> limited. Each such provider has an **Owner only** switch (off by default): turn it on and only your owner gets
> answers from it; everyone else's chain skips to the next step.

The tools must be installed and signed in **as the user the service runs as**, because the login lives in that
user's home folder. On LXC 220 `sibyl.service` runs as root (check: `systemctl show sibyl -p User`; empty means
root), so credentials end up in `/root/.claude` and `/root/.codex`. If you set a `User=` later, log in as that user.

```
ssh -i ~/.ssh/id_ed25519_proxmox root@192.168.1.188
pct enter 220
```

## Node.js (once)

```
apt-get update && apt-get install -y curl
curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
apt-get install -y nodejs
```

## Claude subscription (kind "Claude subscription")

```
npm install -g @anthropic-ai/claude-code
claude setup-token
```

`claude setup-token` prints a URL: open it on your PC, sign in, paste the code back. It makes a long-lived token
for your subscription. Put it where the service sees it, in the unit's environment:

```
systemctl edit sibyl      # add:  [Service]
                          #       Environment=CLAUDE_CODE_OAUTH_TOKEN=<the token>
systemctl restart sibyl
```

Alternative: run `claude` once, choose "Claude account with subscription", open the URL on your PC and paste the
code; that stores the login in `/root/.claude`. Check: `claude -p "say hi" --tools ""`.

## ChatGPT subscription (kind "ChatGPT subscription")

```
npm install -g @openai/codex
codex login --device-auth
```

Open the printed URL on your PC, enter the code, sign in with ChatGPT. (If device login isn't offered: run
`codex login` on your PC, then copy `~/.codex/auth.json` to `/root/.codex/auth.json` on the LXC, e.g.
`scp ~/.codex/auth.json root@192.168.1.220:/root/.codex/`.) Check:
`cd /tmp && codex exec --skip-git-repo-check --sandbox read-only "say hi"`.

## In Sibyl

Providers, Add provider, pick the subscription type, save, then use the Models button to see the model names
(Claude: `sonnet`, `opus`, `haiku`; Codex: `gpt-5`, `gpt-5-codex`...), and add it to a chain. Optional
"command" in the provider's `extra` can point at a specific executable if it isn't on the service's PATH.
Pictures: Codex gets them (`-i`); the Claude CLI path is text only.
