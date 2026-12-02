"""학습용 규정 텍스트가 없으면 시작 시 생성합니다."""

import json

from shared.core.config import get_settings

SAMPLE_POLICIES = [
    {
        "doc_id": "hr-remote",
        "title": "재택근무 규정",
        "department": "인사",
        "text": "제1조 목적\n재택근무 운영의 기준과 신청 절차를 정한다.\n\n"
        "제2조 근무 횟수\n임직원은 주 2회까지 재택근무를 신청할 수 있다. "
        "재택근무를 희망하는 날의 전날 오후 3시까지 근태 시스템에서 신청하고 팀장의 승인을 받아야 한다.\n\n"
        "제3조 협업과 보안\n오전 10시부터 오후 4시까지 공통 협업 시간을 준수한다. "
        "회사에서 지급한 장비와 VPN을 사용하며 고객 정보를 개인 기기에 저장하지 않는다.",
    },
    {
        "doc_id": "hr-leave",
        "title": "연차휴가 신청 규정",
        "department": "인사",
        "text": "제1조 연차휴가\n연차휴가는 잔여 일수 범위에서 신청한다.\n\n"
        "제2조 신청 절차\n휴가 시작일 3영업일 전까지 근태 시스템에서 신청하고 팀장의 승인을 받는다. "
        "긴급한 사유가 발생한 경우에는 팀장에게 먼저 연락한 뒤 사후 신청할 수 있다.\n\n"
        "제3조 인수인계\n휴가 전에 진행 중인 업무와 담당자 연락처를 팀원에게 전달한다.",
    },
    {
        "doc_id": "dev-review",
        "title": "개발 코드 리뷰 규정",
        "department": "개발",
        "text": "제1조 변경 검토\n모든 운영 코드 변경은 Pull Request를 통해 검토한다.\n\n"
        "제2조 승인 조건\n팀원 1명 이상의 승인과 자동 테스트 통과 후 병합한다. "
        "결제와 인증 코드 변경에는 담당자의 추가 검토가 필요하다.\n\n"
        "제3조 비밀정보\nAPI 키와 데이터베이스 비밀번호는 소스 코드에 기록하지 않고 환경변수로 관리한다.",
    },
    {
        "doc_id": "finance-expense",
        "title": "출장비 정산 규정",
        "department": "재무",
        "text": "제1조 정산 기한\n출장 종료 후 7일 이내에 비용 정산을 신청한다.\n\n"
        "제2조 증빙\n법인카드 영수증과 출장 목적을 제출한다. 교통비는 실비로 정산하며 "
        "숙박비는 1박당 12만원까지 지원한다. 한도를 초과하는 숙박은 사전 승인이 필요하다.\n\n"
        "제3조 승인\n팀장 검토 후 재무팀이 지급을 처리한다.",
    },
]


def ensure_sample_data() -> None:
    directory = get_settings().data_dir
    directory.mkdir(parents=True, exist_ok=True)
    policies = directory / "policies.json"
    if not policies.exists():
        policies.write_text(
            json.dumps(SAMPLE_POLICIES, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    sample_text = directory / "company_policy.txt"
    if not sample_text.exists():
        sample_text.write_text(
            "\n\n".join(item["text"] for item in SAMPLE_POLICIES), encoding="utf-8"
        )
