#!/bin/sh
# Install a pre-commit hook that runs the secret scan on what is about to be committed.
# Run once per clone: sh scripts/install-git-hooks.sh
set -e
root=$(git rev-parse --show-toplevel)
hook="$root/.git/hooks/pre-commit"
cat > "$hook" <<'HOOK'
#!/bin/sh
root=$(git rev-parse --show-toplevel)
python3 "$root/scripts/check_secrets.py" --staged || {
  echo "Commit blocked by the secret scan. Secrets belong in .env, which git ignores." >&2
  exit 1
}
HOOK
chmod +x "$hook"
echo "Installed $hook"
