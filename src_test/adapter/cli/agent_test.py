"""Explicit model demo; importing this module never makes a model request."""

from src_test.config.settings import load_settings


def main() -> None:
    from langchain_openai import ChatOpenAI

    settings = load_settings().director
    settings.require_connection()
    model = ChatOpenAI(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
        temperature=settings.temperature,
        timeout=settings.timeout_seconds,
    )
    response = model.invoke([
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "你是谁？"},
    ])
    print(response.content)


if __name__ == "__main__":
    main()
