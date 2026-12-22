# Runtime-only validation shim (outside repo code): raise the OpenAIEmbeddings
# HTTP timeout so a single 131-chunk full rebuild request can finish on CPU
# Xinference bge-m3 (measured ~86s; repo settings.py hardcodes 30s).
try:
    import langchain_openai

    _orig_init = langchain_openai.OpenAIEmbeddings.__init__

    def _init_with_long_timeout(self, *args, **kwargs):
        rt = kwargs.get("request_timeout")
        if rt is not None and float(rt) < 300.0:
            kwargs["request_timeout"] = 300.0
        return _orig_init(self, *args, **kwargs)

    langchain_openai.OpenAIEmbeddings.__init__ = _init_with_long_timeout
except Exception:
    pass
