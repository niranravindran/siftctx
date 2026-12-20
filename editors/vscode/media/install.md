# Install Siftctx

Siftctx is a Python program (3.11 or newer). Install it with
[uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv tool install "siftctx[all]"
```

Keep the quotes: zsh treats an unquoted `[all]` as a file pattern.

If your terminal then says `siftctx: command not found`, run
`uv tool update-shell` and open a new terminal.

The command is typed into a terminal for you; nothing runs until you press Enter.
