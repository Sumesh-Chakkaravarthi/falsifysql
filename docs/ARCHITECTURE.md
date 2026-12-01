# FalsifySQL Technical Architecture

## 1. Design Principle: Decouple Generation from Falsification

Frontier LLMs optimize next-token plausibility rather than relational grain invariants or statistical exchangeability. FalsifySQL places a deterministic + statistical + RLVR control plane between any AI data agent and production warehouses:

1. **Gate 1 (Zero-LLM Deterministic Verifier):**
   - **AST Security & Multi-Tenancy:** Rejects multi-statement payloads (`COMMIT; DROP SCHEMA ...`), non-read statements, and dangerous UDFs (`pg_sleep`, `query_to_xml`, `dblink`). Injects `tenant_id` predicates onto physical table AST nodes.
   - **Empirical Grain-FD Profiler:** Infers uniqueness ratios, candidate keys, composite snapshot keys `(snapshot_date, sku)`, and empirical `1:1 / 1:N / N:1 / N:M` join expansion factors. Blocks un-deduplicated `SUM`/`COUNT`/`AVG` across `1:N` joins (`FAN_OUT_TRAP`), unpinned periodic snapshots (`SNAPSHOT_SUM_TRAP`), skewed comparison day spans (`PARTIAL_PERIOD_BIAS`), and ungrounded enum literals (`FABRICATED_FILTER_ENUM`).

2. **Gate 2 (Regime Break, Conformal Plausibility & SHAP):**
   - **PELT Changepoint Detection:** Runs Pruned Exact Linear Time L2 changepoint segmentation over daily KPIs and cross-references the `LivingContextStore` for matching dbt/RevOps threshold commits.
   - **Distribution-Free Conformal Plausibility:** Combines quantile regression with Split Conformalized Quantile Regression (CQR), Adaptive Conformal Inference ($\alpha_{t+1} = \alpha_t + \gamma(\alpha - \text{err}_t)$), and an anytime-valid Simple Jumper `OnlineMartingaleTest` to ensure:
     $$P\left(Y_{\text{true}} \in \hat{C}_{\alpha}(X)\right) \ge 1 - \alpha$$
   - **SHAP Slice Attributions & Shadow Invariants:** Computes marginal Shapley contributions alongside Ratio-of-Totals consistency (`AVG(a/b)` rejection) and row-conservation checks.

3. **Gate 3 (Causal Refutation Gate):**
   - Triggered on causal/diagnostic queries (`"Why did..."`, `"Did discount reduce churn?"`). Runs backdoor Doubly-Robust AIPW estimation controlling for observed confounders (`enterprise_tier`, `account_health_score`), followed by **Placebo Treatment Permutation** ($p$-value threshold) and **Unobserved Confounder Sensitivity** stress tests.

4. **Layer 4 (GRPO/RLVR Self-Healing & Counterexample Micro-DB):**
   - Post-trains `Qwen/Qwen3-8B` with Unsloth 4-bit QLoRA + TRL GRPO using a 4-signal deterministic reward:
     $$R(o_i) = 0.20 R_{\text{syntax+safe}} + 0.25 R_{\text{grain-clean}} + 0.40 R_{\text{counterexample-EX}} + 0.15 R_{\text{abstention}}$$
   - Every repair candidate is executed against both the Base DB and a mutated **Counterexample Micro-DB** (duplicating `1:N` child rows and adding extra `snapshot_date` partitions) to eliminate reward hacking.
   - Served with `vLLM` + `XGrammar` (`--structured-outputs-config.enable_in_reasoning=True`) using JSON schema + SQL EBNF grammar constraints.
