"""Evaluate the new synthetic acceptance cases through the configured LLM."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from config import CFG, load_keywords  # noqa: E402
from processors.paper_relevance import PaperRelevanceChecker  # noqa: E402
from tools.evaluate_relevance import score_predictions  # noqa: E402


def main():
    """Save acceptance predictions separately from historical human labels.

    Returns
    -------
    None
        Prints accuracy and any mismatched case identifiers.
    """
    source = PROJECT_ROOT / "benchmarks/relevance_relaxed_20260921.jsonl"
    cases = [json.loads(line) for line in source.read_text().splitlines()]
    checker = PaperRelevanceChecker(load_keywords())

    def predict(case):
        prompt = checker.build_default_prompt(case["title"], case["abstract"])
        result = json.loads(
            checker.call_deepseek_api(prompt, CFG.LLM_API_CONFIG_DICT_RELE)
        )
        return {
            "id": case["id"],
            "predicted_category": result["PredictedCategory"],
            "result": result,
        }

    with ThreadPoolExecutor(max_workers=4) as executor:
        predictions = list(executor.map(predict, cases))
    directory = PROJECT_ROOT / "data/relevance_reassessment"
    directory.mkdir(exist_ok=True, parents=True)
    destination = directory / "relaxed-boundary-predictions.jsonl"
    destination.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False) + "\n" for row in predictions
        )
    )
    print(
        json.dumps(score_predictions(cases, predictions), ensure_ascii=False)
    )
    print(
        "mismatches:",
        [
            case["id"]
            for case, prediction in zip(cases, predictions, strict=True)
            if case["gold_category"] != prediction["predicted_category"]
        ],
    )


if __name__ == "__main__":
    main()
