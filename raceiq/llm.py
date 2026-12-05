"""Azure OpenAI connection. Keys come from the environment or Streamlit secrets,
never from the code.

Settings (set them as environment variables locally, or in Streamlit's
"Secrets" for the live app):

    AZURE_OPENAI_ENDPOINT               https://<your-resource>.openai.azure.com
    AZURE_OPENAI_API_KEY                the resource key
    AZURE_OPENAI_DEPLOYMENT             chat model deployment name, e.g. gpt-4o-mini
    AZURE_OPENAI_EMBEDDING_DEPLOYMENT   optional, e.g. text-embedding-3-small
    AZURE_OPENAI_API_VERSION            optional, defaults to 2024-10-21

In production on Azure, the key would be replaced by Managed Identity
(azure_ad_token_provider), so no secret is stored anywhere.
"""

import os
from functools import lru_cache

DEFAULT_API_VERSION = "2024-10-21"


def setting(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value:
        return value
    try:  # Streamlit Cloud secrets, when running inside the app
        import streamlit as st

        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:
        pass
    return default


def llm_available() -> bool:
    return all(setting(k) for k in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_DEPLOYMENT"))


def embeddings_available() -> bool:
    return llm_available() and bool(setting("AZURE_OPENAI_EMBEDDING_DEPLOYMENT"))


@lru_cache(maxsize=1)
def client():
    from openai import AzureOpenAI

    return AzureOpenAI(
        azure_endpoint=setting("AZURE_OPENAI_ENDPOINT"),
        api_key=setting("AZURE_OPENAI_API_KEY"),
        api_version=setting("AZURE_OPENAI_API_VERSION", DEFAULT_API_VERSION),
        max_retries=2,
        timeout=60,
    )


def chat_deployment() -> str:
    return setting("AZURE_OPENAI_DEPLOYMENT")


def embed(texts: list[str]) -> list[list[float]]:
    resp = client().embeddings.create(model=setting("AZURE_OPENAI_EMBEDDING_DEPLOYMENT"), input=texts)
    return [d.embedding for d in resp.data]
