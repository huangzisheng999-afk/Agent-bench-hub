# Third-Party Reference Fingerprint Data Notices

Agent Bench bundles multiple offline reference banks, numerical modules, local
test fixtures and procedurally generated media. Their terms and scopes differ.
Reference membership does not establish independent validation or service identity.

## 1. `pamela-openrouter-8cell-v1.json`
- **Upstream Repository**: `udtu/verifyllmapi` (`skill/verify-llm-api/references/pamela-openrouter-8cell-v1.json`)
- **Dataset Provenance**: PAMELA OpenRouter 8-cell behavioral distribution reference bank (Zenodo DOI `10.5281/zenodo.21278557`), 161 models across 30 labs, 8 multilingual single-word cells.
- **Distribution**: [Verify LLM API](https://github.com/udtu/verifyllmapi) (MIT; Copyright (c) 2026 Verify LLM API, see PAMELA-LICENSE.txt). The included file is their reduced, normalized eight-cell distribution, not the original archive.
- **Data attribution**: Tomáš Bruckner (2026), *Single-token output distributions as behavioral fingerprints of large language models*, v1, [Zenodo](https://doi.org/10.5281/zenodo.21278557), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Selection, normalization, aggregation and split statistics are modifications of the raw observations. The authors do not endorse Agent Bench. The MIT notice does not supersede data attribution.
- **Git Blob SHA**: `bdbb4495d48c0e0b7bb1e6f15f7f2bc55a51ca7b`
- **SHA-256**: `51f3f63cbcfb56b151055d2d10e36a9cc2f0644cc68b580784853d68951fa866` (138,504 bytes, verified against upstream manifest)

## 2. `tokenizer_bank.json`
- **Upstream Repository**: `Ikaleio/dubias` (`data/tokenizer_bank.json`)
- **Dataset Provenance**: `tokenizer-bank-v1`, 72 multilingual/structural probes covering 62 tokenizer equivalence classes (280 candidate models / 290 tokenizers) and 8 first-party API vendor rules.
- **License**: MIT License
- **Git Blob SHA**: `a6d83247264eed64550ac3e2a5e76fa6f804c197`
- **SHA-256**: `6dbf15a693deabfc36c4dfab9da64e9cdeee518f54eecf9cc69567ff5af26723` (78,722 bytes)

## 3. `shared_detector.bin` & `dubias_demo_samples.json`
- **Upstream Repository**: `Ikaleio/dubias` (`data/shared_detector.bin` at commit `fec1f13a4a747eddbe6b787dd07d4d70a6eb5c08`, plus 4 holdout sample groups from `holdout/samples.jsonl` at commit `63661b98e1581599a4b3483aa328bba97e4483e9`)
- **Dataset Provenance**: `shared-detector-v2` built `2026-12-22T07:32:45.044Z`, covering 89 flagship 2026 models including `deepseek-v4.1-flash-1214` (ds1214), `deepseek-v4.1-flash-1017`, `gpt-6.3-astra`, `gemini-4-neon/hydrogen/carbon/argon`, `gemini-helium`, `claude-opus-5.6`, `claude-sonnet-5.6`, `claude-opus-5.5`, `qwen4-max`, `glm-5.4`, `kimi-k3.2-flash`, `mistral-5-flash/nano`.
- **License**: MIT License
- **Git Blob SHA**: `093977f2109f835a92df8a9dbc63ba6a3950e202`
- **SHA-256**: `3910a6041914fdcee18b55bbd7e210a1d59164087365d81e934023549a8b0a82` (13,127,708 bytes)


## 4. `dubias_retest_samples.json`
- Four additional triplets from `Ikaleio/dubias` holdout/samples.jsonl at commit `63661b98e1581599a4b3483aa328bba97e4483e9`. Same MIT terms as the Dubias data listed above. Group and response fields retained for offline replay. These examples do not supply an open-set calibration set.
- SHA-256 `7d108ddc90b2d622701679f5d42cc89fcbc543a587c3fa7f8acb7ee620086af9`.

## 5. `kbf-brief.json`
- Abbreviated and reformatted by Agent Bench from KBF Authors, 2026, `Ooo0ption/KBF` `probes/reference` at commit `00e2dd0a4b28601913d43449fbd0575e62c4e553`. 38 references (including `openai/gpt-6.3-astra`, `z-ai/glm-5.4`, `moonshotai/kimi-k3.1-pro`), up to three name/value pairs per selected domain. Full details in [KBF-NOTICE.md](KBF-NOTICE.md). The Apache-2.0 license is included in [KBF-LICENSE.txt](KBF-LICENSE.txt).
- SHA-256 `d2cc2cd0ce83e431e93e229311cea214d647cf1000fb1f2897613b91bd3d770b`.

Equivalent tool choices, local task scoring, paired summaries and record export use new Agent Bench implementations. No upstream AgentProv, BFCL, Inspect AI or EvalSig executables or full datasets are distributed here.

## 6. Version verification numerical kernel

`app/dubias_kernel/` contains the five unmodified numerical modules from
[Ikaleio/dubias Python SDK](https://github.com/Ikaleio/dubias/tree/fec1f13a4a747eddbe6b787dd07d4d70a6eb5c08/sdk/python/src/lmfpd)
(`_context`, `_features`, `_ranker`, `_rerank`, `_sequence`), MIT,
Copyright (c) 2026 xqy2006. See DUBIAS-LICENSE.txt. No SDK transport or
automatic downloads. Pairwise reference checks and routing decisions are
Agent Bench policies, not upstream calibration.

## 7. Other assets

* `model_profiles.json` is a local capability mapping, not a ground-truth version oracle.
* `media_atoms/manifest.json` and `media_atoms/atoms.bin` are locally generated geometry and synthesized non-musical audio primitives; see `media_atoms/NOTICE.txt` and `tools/build_media_atoms.py`.
* See `tools/banks.json` for the nine pinned data hashes. Private enrolled models,
  reviewed imports, histories and credentials are excluded from release payloads.
