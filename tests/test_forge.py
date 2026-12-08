"""The AI's own git account: [push] and pull requests on a Forgejo server, with the API faked."""
import asyncio
import base64
import unittest

from sibyl_app import forge
from sibyl_app.computer import ComputerError

SETTINGS = {"forge.url": "https://git.example.com", "forge.user": "jarvis", "forge.token": "t"}


class FakeForge(forge.Forge):
    def __init__(self, repos, trees):
        super().__init__(SETTINGS, session=object())
        self._own = False
        self.repos, self.trees, self.calls = repos, trees, []

    async def call(self, method, path, payload=None, ok=(200, 201, 204), params=None):
        self.calls.append((method, path, payload))
        if method == "GET" and path.startswith("/repos/") and "/git/trees/" in path:
            full = path[len("/repos/"):].split("/git/trees/")[0]
            if full not in self.trees:
                raise ComputerError("git.example.com said 404: not found")
            return {"tree": [{"path": p, "sha": s, "type": "blob"} for p, s in self.trees[full].items()]}
        if method == "GET" and path.startswith("/repos/"):
            full = path[len("/repos/"):]
            if full not in self.repos:
                raise ComputerError("git.example.com said 404: not found")
            return self.repos[full]
        if method == "POST" and path == "/user/repos":
            full = f"jarvis/{payload['name']}"
            self.repos[full] = {"full_name": full, "default_branch": "main", "html_url": f"https://git.example.com/{full}"}
            self.trees[full] = {"README.md": "x"}
            return self.repos[full]
        if method == "POST" and path.endswith("/forks"):
            name = path.split("/")[3]
            full = f"jarvis/{name}"
            self.repos[full] = {"full_name": full, "default_branch": "main", "fork": True}
            self.trees[full] = dict(self.trees[path[len("/repos/"):-len("/forks")]])
            return self.repos[full]
        if method == "POST" and path.endswith("/pulls"):
            return {"html_url": "https://git.example.com/" + path[len("/repos/"):-len("/pulls")] + "/pulls/1"}
        return {}


def run(c):
    return asyncio.run(c)


class ForgeTests(unittest.TestCase):
    def test_push_makes_the_repo_then_mirrors_the_folder(self):
        f = FakeForge({}, {})
        url, changed, new = run(f.push("site", {"index.html": b"<h1>hi</h1>"}))
        self.assertEqual((url, new), ("https://git.example.com/jarvis/site", True))
        commit = [c for c in f.calls if c[1] == "/repos/jarvis/site/contents"][-1][2]
        ops = {o["path"]: o["operation"] for o in commit["files"]}
        self.assertEqual(ops, {"index.html": "create", "README.md": "delete"})  # the starter README goes
        self.assertEqual(base64.b64decode(commit["files"][0]["content"]), b"<h1>hi</h1>")
        # pushing the same content again changes nothing
        f.trees["jarvis/site"] = {"index.html": forge.blob_sha(b"<h1>hi</h1>")}
        self.assertEqual(run(f.push("site", {"index.html": b"<h1>hi</h1>"}))[1], 0)

    def test_bad_names_are_refused(self):
        with self.assertRaises(ComputerError):
            run(FakeForge({}, {}).push("../etc", {"a": b"x"}))

    def test_pr_without_push_rights_forks_first(self):
        up = {"full_name": "nat/app", "default_branch": "main", "permissions": {"push": False}}
        f = FakeForge({"nat/app": up}, {"nat/app": {"a.txt": forge.blob_sha(b"old")}})
        url = run(f.pull_request("nat/app", "Fix the thing", "details", {"a.txt": b"new"}))
        self.assertEqual(url, "https://git.example.com/nat/app/pulls/1")
        self.assertIn(("POST", "/repos/nat/app/forks", {}), f.calls)
        commit = next(c for c in f.calls if c[1] == "/repos/jarvis/app/contents")[2]
        self.assertTrue(commit["new_branch"].startswith("sibyl/fix-the-thing-"))
        self.assertEqual(commit["files"][0]["operation"], "update")
        pr = next(c for c in f.calls if c[1] == "/repos/nat/app/pulls")[2]
        self.assertEqual(pr["head"], "jarvis:" + commit["new_branch"])

    def test_pr_with_push_rights_branches_in_place(self):
        up = {"full_name": "jarvis/tool", "default_branch": "main", "permissions": {"push": True}}
        f = FakeForge({"jarvis/tool": up}, {"jarvis/tool": {}})
        run(f.pull_request("jarvis/tool", "Add x", "", {"x.py": b"print(1)"}))
        pr = next(c for c in f.calls if c[1].endswith("/pulls"))[2]
        self.assertFalse(pr["head"].startswith("jarvis:"))
