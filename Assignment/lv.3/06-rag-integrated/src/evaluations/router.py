from fastapi import APIRouter

from shared.core.schemas import APIResponse
from src.evaluations.schemas import RegressionRequest, RunRequest
from src.evaluations.service import dataset_response, regression, run_evaluation

router = APIRouter(prefix="/v1/evaluations", tags=["RAGAS Evaluation"])


@router.get("/dataset", summary="카탈로그 기반 Golden QA 조회")
def get_dataset():
    return APIResponse.ok(dataset_response())


@router.post("/run", summary="선택한 파이프라인의 RAGAS 4개 지표 실측")
def run(request: RunRequest):
    return APIResponse.ok(run_evaluation(request))


@router.post("/regression", summary="동일 조건의 Baseline/Improved 회귀 비교")
def compare(request: RegressionRequest):
    return APIResponse.ok(regression(request))
