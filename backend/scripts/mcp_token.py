"""Make a token for the MCP connector (api/mcp.py).

    python scripts/mcp_token.py "<staff name>"               # a new token for one person
    python scripts/mcp_token.py "<staff name>" existing.json # add to the current MCP_TOKENS value

Prints the token ONCE (paste it into Claude's connector dialog, then forget it) and the MCP_TOKENS
value to store in Secret Manager. Only the token's sha256 goes into the secret; nothing is written to disk.
"""
import hashlib
import json
import secrets
import sys


def main():
    if len(sys.argv) not in (2, 3) or not sys.argv[1].strip():
        sys.exit(__doc__)
    name = sys.argv[1].strip()
    tokens = {}
    if len(sys.argv) == 3:
        with open(sys.argv[2], encoding="utf-8") as f:
            tokens = json.load(f)
    token = "geri_" + secrets.token_urlsafe(32)          # 256 bits
    tokens[hashlib.sha256(token.encode()).hexdigest()] = name
    print("Token (shown once; goes in Claude as  Authorization: Bearer <token>):")
    print(token)
    print()
    print("MCP_TOKENS secret value:")
    print(json.dumps(tokens, ensure_ascii=False))


if __name__ == "__main__":
    main()
