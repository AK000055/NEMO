# ORBIT LLM Abstraction Layer — Task List

- [x] Research existing codebase (llm_engine.py, config.py, main.py, requirements.txt)
- [x] Create implementation plan

## Execution

- [/] Create `orbit/config.json`
- [ ] Update `orbit/.env` (add Claude/Gemini/Ollama key slots)
- [ ] Rewrite `core/llm_engine.py` (ProviderBase + 4 providers + LLMRouter + modified LLMEngine)
- [ ] Modify `main.py` (add `_print_llm_status` + `set llm` + `llm_status` handlers + SYSTEM_COMMANDS update)
- [ ] Write `tests/test_llm_abstraction.py`
- [ ] Run existing `test_llm_engine.py` — verify 0 regressions
- [ ] Run `tests/test_llm_abstraction.py` — verify all new tests pass
- [ ] Write test report
