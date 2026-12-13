"""Make a token for the MCP connector (api/mcp.py).

    python backend/scripts/mcp_token.py "<staff name>" --secret-file mcp_tokens.json
    python backend/scripts/mcp_token.py "<staff name>" --add-to old.json --secret-file mcp_tokens.json

Prints the token ONCE: paste it into Claude's connector dialog (Authorization: Bearer <token>) and keep
no other copy. The secret file holds only the token's sha256 and the name, as ASCII JSON (Hebrew names
escaped), so it survives any console encoding; load it with
    gcloud secrets create MCP_TOKENS --data-file=mcp_tokens.json      (first time)
    gcloud secrets versions add MCP_TOKENS --data-file=mcp_tokens.json (later)
then delete it. Without --secret-file the value is printed instead.
"""
import argparse
import hashlib
import json
import secrets


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name", help="the staff name exactly as in the staff sheet")
    ap.add_argument("--add-to", help="an existing MCP_TOKENS JSON file to extend (other people's tokens)")
    ap.add_argument("--secret-file", help="write the MCP_TOKENS value here instead of printing it")
    a = ap.parse_args()
    name = a.name.strip()
    if not name:
        ap.error("name is empty")
    tokens = {}
    if a.add_to:
        with open(a.add_to, encoding="utf-8-sig") as f:
            tokens = json.load(f)
    token = "geri_" + secrets.token_urlsafe(32)          # 256 bits
    tokens[hashlib.sha256(token.encode()).hexdigest()] = name
    value = json.dumps(tokens)                           # ASCII: \u escapes for Hebrew
    print("Token (shown once; goes in Claude as  Authorization: Bearer <token>):")
    print(token)
    print()
    if a.secret_file:
        with open(a.secret_file, "w", encoding="ascii", newline="") as f:
            f.write(value)
        print(f"MCP_TOKENS value written to {a.secret_file} (hash only). Load it into Secret Manager, then delete it.")
    else:
        print("MCP_TOKENS secret value:")
        print(value)


if __name__ == "__main__":
    main()
