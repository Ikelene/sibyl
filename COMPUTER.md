# Computer mode

The AI gets a sandboxed computer: it writes and runs code, clones repos, hosts what it makes (HTML and so on) at a public
address and opens GitHub pull requests. Turn it on under Features, Computer. Anyone who talks to the bot can use it, so the safety
is in the sandbox.

## How it is kept safe

- One throwaway Docker container per conversation: no privileges, all capabilities dropped, no-new-privileges, non-root user,
  read-only root, no host mounts (the workspace is a size-limited tmpfs), CPU / memory / pids / disk limits, removed after
  the idle time (30 min) or 4 hours.
- A dedicated docker network (`sibyl-sandbox`) with iptables rules (`deploy/sandbox-net.sh`): the internet works, every private range,
  the docker gateway and this machine itself (Sibyl's web UI on :8710, the other bots) are refused. Before the first container
  Sibyl proves it: it opens a port on the host and a throwaway container must fail to connect. If it can, computer mode refuses to run.
- The GitHub token stays in Sibyl's process. Changed files are read out of the container and sent to the GitHub API from Sibyl.
- Hosted sites are served by a separate tiny app (`--sites-port`, 8711): GET only, static files from one site's folder, no directory
  listing, no dotfiles, no links. The admin web UI is untouched and stays LAN-only.
- Commands have a time limit; output, files, sites and pull requests have size limits.

## Tags the AI writes

    [run]            shell, many lines             [run: ls -la]  (one line)
    [/run]
    [write: path]    file content                  [write: path | content]  (one line)
    [/write]
    [read: path]     [clone: https://github.com/owner/repo]   [host: folder or file]   [pr: owner/repo | title | body]

## Setting it up on the host (LXC 220)

1. Docker installed and running (an LXC needs `nesting=1`, and the iptables modules available from the host).
2. `docker build -t sibyl-sandbox computer/`
3. `sh deploy/sandbox-net.sh up && sh deploy/sandbox-net.sh test` and install `deploy/sibyl-sandbox-net.service`.
4. Hosting: a wildcard DNS record `*.sites.example.com` pointing at the static host port (8711) through the cloudflared tunnel or
   the VPS, then Settings, Computer, hosting domain `sites.example.com`.
5. GitHub: a fine-grained token (contents and pull requests: write) in Settings, and the repos it may use.
