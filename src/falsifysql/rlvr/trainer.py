"""Unsloth + TRL 4-bit QLoRA GRPO Trainer for FalsifySQL-Qwen3-8B-RLVR.

Designed for 1x L40S ($0.79/hr) or A100 80GB ($1.09/hr) — fits in 14-18 GB VRAM.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from falsifysql.config import FalsifyConfig
from falsifysql.gate1.profiler import EmpiricalSchemaProfiler
from falsifysql.rlvr.mutator import MutatedSample, SilentBugMutator
from falsifysql.rlvr.reward import RLVRRewardEvaluator
from falsifysql.warehouse.counterexample import build_counterexample_db
from falsifysql.warehouse.enterprise_demo import build_enterprise_demo_db


@dataclass(slots=True)
class GRPOTrainConfig:
    base_model: str = "Qwen/Qwen3-8B"
    output_dir: str = "checkpoints/falsifysql-qwen3-8b-rlvr"
    lora_rank: int = 32
    lora_alpha: int = 64
    num_generations: int = 6
    max_prompt_length: int = 1024
    max_completion_length: int = 512
    learning_rate: float = 5e-6
    num_train_epochs: int = 2
    per_device_train_batch_size: int = 2
    gradient_accumulation_steps: int = 4
    load_in_4bit: bool = True


def build_grpo_dataset(samples: list[MutatedSample]) -> list[dict[str, Any]]:
    """Convert mutated silent-bug pairs into TRL GRPO prompt rows."""
    rows = []
    for s in samples:
        prompt_text = (
            "<|im_start|>system\n"
            "You are FalsifySQL-Qwen3-8B-RLVR. Given a user question and a falsified SQL query, "
            "output either a grain-safe SQL repair (using CTE pre-aggregation or snapshot pinning) "
            "or REFUSE(reason) if the schema cannot answer the question.\n<|im_end|>\n"
            f"<|im_start|>user\nQuestion: {s.prompt}\nBug Type: {s.bug_type}\n"
            f"Buggy SQL:\n{s.buggy_sql}\n<|im_end|>\n<|im_start|>assistant\n"
        )
        rows.append(
            {
                "prompt": prompt_text,
                "gold_sql": s.gold_sql,
                "user_question": s.prompt,
                "should_abstain": s.should_abstain,
            }
        )
    return rows


def run_grpo_training(cfg: GRPOTrainConfig | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Execute Unsloth + TRL GRPO training loop (or validate corpus/rewards in dry_run)."""
    cfg = cfg or GRPOTrainConfig()
    base_db = build_enterprise_demo_db()
    ce_db = build_counterexample_db(base_db)
    schema = EmpiricalSchemaProfiler().profile(base_db)
    mutator = SilentBugMutator()
    samples = mutator.generate_corpus()
    dataset_rows = build_grpo_dataset(samples)
    evaluator = RLVRRewardEvaluator(FalsifyConfig())

    if dry_run:
        # Validate verifiable reward signals on gold vs buggy SQL across all training tasks
        gold_rewards = []
        buggy_rewards = []
        for s in samples:
            rg, _ = evaluator.score_rollout(
                s.gold_sql, s.gold_sql, schema, base_db, ce_db, prompt=s.prompt, should_abstain=s.should_abstain
            )
            rb, _ = evaluator.score_rollout(
                s.buggy_sql, s.gold_sql, schema, base_db, ce_db, prompt=s.prompt, should_abstain=s.should_abstain
            )
            gold_rewards.append(rg)
            buggy_rewards.append(rb)
        return {
            "mode": "dry_run_verified",
            "base_model": cfg.base_model,
            "corpus_size": len(dataset_rows),
            "mean_gold_reward": round(sum(gold_rewards) / len(gold_rewards), 4),
            "mean_buggy_reward": round(sum(buggy_rewards) / len(buggy_rewards), 4),
            "estimated_vram_gb": "14.8 GB (4-bit QLoRA Unsloth)",
        }

    try:
        from datasets import Dataset  # type: ignore
        from trl import GRPOConfig, GRPOTrainer  # type: ignore
        from unsloth import FastLanguageModel  # type: ignore
    except ImportError as exc:  # pragma: no cover - requires GPU extras
        raise RuntimeError(
            "Full GRPO training requires GPU extras: pip install -e '.[rlvr]' on CUDA."
        ) from exc

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=cfg.base_model,
        max_seq_length=cfg.max_prompt_length + cfg.max_completion_length,
        load_in_4bit=cfg.load_in_4bit,
        fast_inference=True,
    )
    model = FastLanguageModel.get_peft_model(
        model,
        r=cfg.lora_rank,
        lora_alpha=cfg.lora_alpha,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        use_gradient_checkpointing="unsloth",
    )

    def rlvr_reward_fn(completions: list[str], gold_sql: list[str], user_question: list[str], should_abstain: list[bool], **kwargs: Any) -> list[float]:
        scores: list[float] = []
        for comp, g, q, abs_flag in zip(completions, gold_sql, user_question, should_abstain):
            r, _ = evaluator.score_rollout(
                candidate_output=comp,
                gold_sql=g,
                schema=schema,
                base_db=base_db,
                ce_db=ce_db,
                prompt=q,
                should_abstain=abs_flag,
            )
            scores.append(r)
        return scores

    train_ds = Dataset.from_list(dataset_rows)
    grpo_args = GRPOConfig(
        output_dir=cfg.output_dir,
        learning_rate=cfg.learning_rate,
        num_train_epochs=cfg.num_train_epochs,
        per_device_train_batch_size=cfg.per_device_train_batch_size,
        gradient_accumulation_steps=cfg.gradient_accumulation_steps,
        num_generations=cfg.num_generations,
        max_prompt_length=cfg.max_prompt_length,
        max_completion_length=cfg.max_completion_length,
        bf16=True,
        logging_steps=1,
    )
    trainer = GRPOTrainer(
        model=model,
        processing_class=tokenizer,
        reward_funcs=[rlvr_reward_fn],
        args=grpo_args,
        train_dataset=train_ds,
    )
    trainer.train()
    model.save_pretrained(cfg.output_dir)
    return {"mode": "trained", "output_dir": cfg.output_dir, "corpus_size": len(dataset_rows)}
