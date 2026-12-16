"""Store the project's two secrets in AWS, encrypted. Run once before deploying.

python scripts/setup_secrets.py
python scripts/setup_secrets.py --gemini     (also asks for your Gemini API key)

They go to SSM Parameter Store, so they never end up in git or in the Terraform state.
"""

import argparse
import getpass
import secrets

import boto3


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--project", default="sheetflow")
    parser.add_argument("--region", default="ap-south-1")
    parser.add_argument("--gemini", action="store_true", help="store a Gemini API key")
    parser.add_argument("--new-token", action="store_true", help="replace the access token")
    options = parser.parse_args()
    ssm = boto3.client("ssm", region_name=options.region)

    def save(name, value, overwrite):
        ssm.put_parameter(
            Name=f"/{options.project}/{name}",
            Value=value,
            Type="SecureString",
            Overwrite=overwrite,
        )

    token = secrets.token_urlsafe(24)
    try:
        save("api-token", token, overwrite=options.new_token)
        print(f"Dashboard access token (keep it private): {token}")
    except ssm.exceptions.ParameterAlreadyExists:
        print("The access token already exists. Use --new-token to replace it.")

    if options.gemini:
        key = getpass.getpass("Gemini API key (hidden while you paste): ").strip()
        if not key:
            raise SystemExit("No key entered, nothing saved.")
        save("gemini-api-key", key, overwrite=True)
        print("Gemini API key saved.")

    print("Running functions keep old values until their next cold start.")


if __name__ == "__main__":
    main()
