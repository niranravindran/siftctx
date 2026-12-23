"use strict";
const test = require("node:test");
const assert = require("node:assert");
const fs = require("fs");
const path = require("path");
const { HELP, LINKS, INSTALL, REINSTALL, findSiftctx } = require("../help");

test("copyable commands quote [all] for zsh", () => {
  for (const cmd of [INSTALL, REINSTALL]) assert.ok(cmd.includes('"siftctx[all]"'), cmd);
  const root = path.join(__dirname, "..");
  for (const file of ["README.md", "package.json", ...fs.readdirSync(path.join(root, "media")).map((f) => "media/" + f)]) {
    const text = fs.readFileSync(path.join(root, file), "utf8");
    assert.ok(!/[^"'\\]siftctx\[all\][^"'\\]/.test(text), `unquoted siftctx[all] in ${file}`);
  }
});

test("help entries open a link on GitHub or one of our commands", () => {
  const pkg = require("../package.json");
  const ours = new Set(pkg.contributes.commands.map((c) => c.command));
  for (const group of HELP) {
    for (const item of group.items) {
      if (item.command) assert.ok(ours.has(item.command), item.command);
      else assert.ok(/^https:\/\/(github\.com\/niranravindran\/siftctx|docs\.astral\.sh)/.test(item.link), item.link);
    }
  }
  assert.ok(Object.values(LINKS).some((l) => l.endsWith("/discussions")));
});

test("finds siftctx on PATH or in uv's tool folder", () => {
  const have = new Set(["/usr/local/bin/siftctx"]);
  assert.strictEqual(findSiftctx({ PATH: "/usr/bin:/usr/local/bin" }, "/h", "darwin", (p) => have.has(p)), "/usr/local/bin/siftctx");
  // VS Code started from the Dock: PATH without ~/.local/bin.
  const uv = new Set(["/h/.local/bin/siftctx"]);
  assert.strictEqual(findSiftctx({ PATH: "/usr/bin" }, "/h", "darwin", (p) => uv.has(p)), "/h/.local/bin/siftctx");
  assert.strictEqual(findSiftctx({ PATH: "/usr/bin" }, "/h", "linux", () => false), null);
  const win = new Set(["C:\\Users\\a\\.local\\bin\\siftctx.exe"]);
  assert.strictEqual(
    findSiftctx({ Path: "C:\\Windows" }, "C:\\Users\\a", "win32", (p) => win.has(p)),
    "C:\\Users\\a\\.local\\bin\\siftctx.exe",
  );
});

test("walkthrough steps and views point at files that exist", () => {
  const pkg = require("../package.json");
  const root = path.join(__dirname, "..");
  for (const step of pkg.contributes.walkthroughs[0].steps) assert.ok(fs.existsSync(path.join(root, step.media.markdown)));
  assert.ok(fs.existsSync(path.join(root, pkg.contributes.viewsContainers.activitybar[0].icon)));
  assert.deepStrictEqual(pkg.contributes.views.siftctx.map((v) => v.name), ["Savings", "Accounts", "Setup", "Help"]);
  for (const key of ["siftctx.port", "siftctx.refreshSeconds"]) {
    assert.strictEqual(pkg.contributes.configuration.properties[key].scope, "machine");
  }
});
