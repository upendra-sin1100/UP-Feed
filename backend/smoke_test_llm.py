import os

from app.llm import _call_gemini, _call_groq, _call_openrouter


def main() -> int:
    messages = [{"role": "user", "content": "Reply with the single word OK."}]
    providers = (
        ("Groq", "GROQ_API_KEY", lambda: _call_groq(messages, "fast")),
        ("Gemini", "GEMINI_API_KEY", lambda: _call_gemini(messages)),
        ("OpenRouter", "OPENROUTER_API_KEY", lambda: _call_openrouter(messages)),
    )
    failed = False
    for provider, env_key, call in providers:
        if not os.getenv(env_key):
            print(f"{provider}: skipped ({env_key} is not set)")
            failed = True
            continue
        try:
            result = call()
            if not result:
                raise RuntimeError("provider returned no text")
            print(f"{provider}: OK")
        except Exception as error:
            print(f"{provider}: FAILED ({type(error).__name__})")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
