# Home Assistant용 LINAK DPI1C

> **English:** [README.md](README.md)

LINAK DPI1C 높이 조절 책상 패널을 Bluetooth로 제어하고 모니터링하는 비공식
Home Assistant 사용자 지정 통합 구성요소입니다. 패널의 공식 하드웨어 기능과
사용 방법은
[LINAK DPI1C 제품 페이지](https://www.linak.com/products/controls/dpi-with-display)와
[DPI 사용자 설명서](https://cdn.linak.com/-/media/files/user-manual-source/en/deskline-dpi-desk-panels-and-desk-control-app-user-manual-eng.pdf)를
참조하십시오.

이 독립 프로젝트는 LINAK 또는 Home Assistant 프로젝트와 제휴 관계가 없으며,
해당 단체의 보증이나 지원을 받지 않습니다.

## 안전 경고

**이 통합 구성요소는 실제 책상을 움직일 수 있습니다. 사람, 반려동물, 케이블,
의자 및 기타 장애물이 없는지 확인하고, 책상을 정지할 수 있는 가까운 곳에서
제조사의 안전 지침에 따라 사용하십시오.**

**목표 높이**를 변경하거나 **위로 이동**, **아래로 이동** 또는 값이 저장된
**프리셋 1–4** 버튼을 누르면 실제 움직임이 시작됩니다. 보통 바로 움직이지만
블루투스 연결이 느리면 몇 초 뒤에 움직이기 시작할 수도 있습니다. 실수로 이러한
제어를 작동하지 않도록 주의하고, 책상을 지켜보는 사람이 없을 때는 움직임을
자동화하지 마십시오. 이 통합 구성요소는 책상의 안전 시스템이나 사용자의
책임 있는 감독을 대체하지 않습니다.

## 호환성과 요구 사항

- 2026-12-29에 Home Assistant **2026.12.2**에서 마지막으로 테스트했습니다. 최소
  지원 버전은 확인하지 않았습니다.
- Bluetooth가 활성화된 LINAK DPI1C 책상 패널이 필요합니다.
- Home Assistant의
  [Bluetooth 통합 구성요소](https://www.home-assistant.io/integrations/bluetooth/)가
  필요합니다.
- 테스트한 연결 경로는 활성 연결을 지원하는 Home Assistant Bluetooth Proxy를
  사용합니다. Proxy는 온라인 상태이고 연결 가능하며 통신 범위 안에 있어야
  하고, 사용 가능한 연결 슬롯이 있어야 합니다.
- Bluetooth Proxy 없이 Home Assistant 호스트의 Bluetooth 어댑터로 직접 연결하는
  방식은 테스트하지 않았습니다.
- 설정할 때 책상이 깨어 있고 광고 중이어야 합니다. 다른 앱이 책상의 Bluetooth
  연결을 점유하면 Home Assistant가 연결하지 못할 수 있습니다.

## 설치

### Home Assistant Marketplace

[![내 Home Assistant의 Marketplace에서 이 저장소 열기](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=kkqq9320&repository=ha-linak-dpi1c-control&category=integration)

Home Assistant 2026.11부터 HACS 대신 기본 제공 **Marketplace**를 사용합니다. 이
저장소는 Marketplace의 기본 목록에 없으므로 링크로 추가합니다. GitHub 계정을 아직
연결하지 않았다면 추가할 때 연결하라는 안내가 나옵니다.

1. **설정 → Marketplace**에서 **링크로 추가**(Add from link)를 선택합니다.
2. **GitHub 링크**에 `https://github.com/kkqq9320/ha-linak-dpi1c-control`을
   입력하고 추가합니다.
3. 목록에서 **LINAK DPI1C**를 열고 **설치**를 선택합니다.
4. 다시 시작하라는 안내가 나오면 Home Assistant를 다시 시작합니다.
5. [페어링과 설정](#페어링과-설정)으로 이어 갑니다.

새 버전은 **설정 → 업데이트**에 표시됩니다. 업데이트한 뒤에는 매번 Home
Assistant를 다시 시작합니다.

Home Assistant 2026.10 이하에서는 [HACS](https://hacs.xyz/)를 열고 오른쪽 위
메뉴의 **Custom repositories**에서 같은 주소를 **Integration** category로
추가합니다. 그다음 **Download**를 선택하고 Home Assistant를 다시 시작합니다.

### 수동 설치

1. 이 저장소 또는 최신 릴리스 압축 파일을 다운로드합니다.
2. `custom_components/linak_dpi1c`를 Home Assistant 설정 디렉터리의
   `/config/custom_components/linak_dpi1c`로 복사합니다. 최종 디렉터리 바로
   아래에 `manifest.json`이 있어야 하며 저장소 디렉터리가 한 단계 더 중첩되면
   안 됩니다.
3. Home Assistant를 다시 시작합니다.

이 디렉터리 구조와 재시작 절차는 Home Assistant의 공식
[`custom_components` 설치 안내](https://developers.home-assistant.io/docs/development_tips/#test-core-integration-changes-in-your-production-home-assistant-environment)를
따릅니다.

## 페어링과 설정

1. 책상을 깨우고 활성 연결을 지원하는 Home Assistant Bluetooth Proxy의 통신
   범위 안에 둡니다.
2. Home Assistant에서 **설정 → 기기 및 서비스**로 이동합니다.
3. 검색된 통합 구성요소에 **LINAK DPI1C**가 표시되면 **설정**을 선택합니다.
   표시되지 않으면 **통합 구성 요소 추가**를 선택하고 **LINAK DPI1C**를 검색해
   엽니다.
4. 요청되면 Home Assistant에서 사용할 기기 이름과 책상의 Bluetooth 주소를
   입력합니다.
5. 양식을 제출합니다. 설정 과정은 책상에 연결해 데이터를 읽는 방법으로 연결
   가능 여부를 확인합니다. 현재 광고 데이터를 사용할 수 있는 경우에는 기기를
   만들기 전에 해당 데이터가 호환되는 DPI1C를 식별하는지도 확인합니다.

## 지원 엔티티와 기능

엔티티 ID에는 설정한 기기 이름이 포함되므로 아래 표시 이름과 다를 수 있습니다.

| Entity type | 엔티티와 동작 |
| --- | --- |
| Binary sensor | **이동 중** 상태와 진단용 **연결됨** 상태 |
| Number | **목표 높이**(값을 설정하면 움직임 시작)와 설정용 **측정 높이** |
| Button (Movement) | **위로 이동**, **아래로 이동**, **이동 정지** |
| Button (Preset) | **프리셋 1–4**로 이동, 현재 높이를 프리셋 1–4에 저장, 프리셋 1–4 삭제 |
| Button (Configuration) | **측정 높이 적용**과 **연결 해제** |
| Sensor | 현재 **높이**, **속도**(mm/s), **모터 방향**, 프리셋 1–4에 저장된 높이, 진단용 **현재 오류**와 **블루투스 수신** |
| Event | **마지막 오류**, **미해석 신호**, **충돌 방지 추정**, **HA 이동 명령** |
| Switch | **Bluetooth 연결**, **키 잠금**, **원터치 구동** |
| Select | **키 잠금 방식**과 **키 잠금 시간**(3초, 6초 또는 10초) |
| Text | 컨트롤러의 **이름**(출력 가능한 ASCII 문자 1–12자) |

**Bluetooth 연결**을 끄거나 **연결 해제**를 누르면 다른 Bluetooth 클라이언트가
사용할 수 있도록 연결을 해제합니다. Home Assistant 제어를 다시 시작하려면
**Bluetooth 연결**을 켭니다.

### 정지와 방향 전환

**이동 정지**를 누르면 책상이 약 0.5초 동안 더 움직이다가 멈춥니다. **이동 중**은
책상이 완전히 멈췄다고 알릴 때까지 켜져 있습니다.

책상은 완전히 멈추고 잠시 지나기 전에는 새 목표를 받지 않습니다. 그래서 **이동
정지** 직후에 요청한 이동이나 움직이는 도중에 바꾼 목표는 약 2초 뒤에 시작됩니다.

이동 중에는 Home Assistant가 약 50ms마다 목표 높이를 다시 보냅니다. 직전
목표를 Bluetooth로 보내기 시작한 지 200ms 이상 지났으면 반복 전송을 끝내고
같은 연결로 정지 명령 전송을 시도합니다. 이미 Bluetooth에 넘긴 명령은 취소할 수
없고 책상은 관성으로 더 움직일 수 있습니다. 책상이 멈췄고 이동 경로가 비었는지
확인한 뒤 새로 이동을 요청하십시오. 중단한 요청은 자동으로 재개하지 않습니다.
자동화가 따로 보낸 이동 명령도 새 요청으로 처리합니다.

## 책상이 멈췄을 때 확인할 기록

**설정 → 기기 및 서비스 → LINAK DPI1C**에서 책상을 선택하고 **진단**을
엽니다. 연결이 끊기면 **현재 오류**는 사용할 수 없습니다. 오류 수신 상태와
신호 해석 결과를 따로 확인하십시오. 패널이 오류 알림을 지원하지 않거나
알림 구독에 실패해도 책상 제어는 계속 사용할 수 있습니다. 아직 DPI1C의
오류 발생·해제를 판별할 수 있는 신호 형식은 확인되지 않았습니다. 신호가
비어 있거나 해석되지 않으면 현재 오류는 ‘알 수 없음’으로 남습니다.
**마지막 오류**에는 확인된 코드만 기록합니다. 연결할 때 발견한 오류의
시각은 HA가 읽은 때이므로 실제 발생 시각보다 늦을 수 있습니다.

- **충돌 방지 추정**은 책상이 빠르게 방향을 바꿔 3.5~4.5cm 되돌아온 뒤
  멈추면 기록합니다. 손으로 조작해도 비슷하게 움직일 수 있고, 알림이
  끊기면 반전을 놓칠 수 있습니다. 같은 시간대에 HA 명령이 있어도 원인은
  알 수 없습니다. 추정 결과로 책상을 멈추거나 이동을 재시도하지 않으며
  책상의 안전 기능을 대체할 수 없습니다.
- **HA 이동 명령**은 요청, Bluetooth 전송, 처리 결과를 요청 번호로 묶습니다.
  전송 성공은 Bluetooth에 명령을 넘겼다는 뜻입니다. 도착이나 취소 여부는
  종료 사유에서 확인하십시오. 목표 높이를 보내지 않고 정지만 보낼 수도 있습니다.

**활동**에서 책상의 사건 엔티티로 필터링합니다. 통합 구성요소는 확인된 오류,
충돌 방지 추정, 처리가 끝난 명령마다 요약 한 줄을 추가합니다. 내부 정지는
해당 명령에 함께 표시합니다. 필터나 활동 서비스 상태에 따라 요약이 보이지
않을 수 있습니다. 시작 중 기록이 몰리거나 연결 끊김, 재시작, 기록 실패가
있으면 상세 기록도 빠질 수 있어 기록만으로 명령이 없었다고 단정할 수 없습니다.

### 블루투스 수신 기록 읽기

기본으로 켜져 있는 **블루투스 수신** 센서는 책상별로 1부터 수신 순번을
표시합니다. 같은 값도 받을 때마다 순번이 늘어납니다. 다시 연결하면 연결
번호(`connection`)가 바뀌고 순번은 이어집니다. 연결이 끊겨도 마지막 값은
유지합니다. HA를 재시작하거나 통합 구성요소를 다시 불러오면 센서는 빈
상태에서 시작하므로 이전 순번과 구분해서 읽으십시오. 기록을 위해 통신을
추가하거나 이동 판정을 바꾸지 않으며 활동 요약과 장기 통계도 만들지 않습니다.

| 수신 경로(`source`) | 기록하는 내용 |
| --- | --- |
| `notification`, `refresh`, `resync` | 각각 0021 상태 알림, 첫 조회·정기 조회 응답, 이동 중 알림이 뜸해진 뒤 재조회한 응답입니다. 당시 높이 기준(`height_base_cm`)과 바이트 수(`length`)를 남깁니다. 0~512바이트는 전체 원본을 대문자 16진수(`hex_value`)로 남기고 더 길면 원본 대신 `omitted: true`를 표시합니다. |
| `calibration`, `preset` | 0011 응답에서 적용한 높이 기준(`height_base_cm`) 또는 프리셋 번호(`preset_slot`, 빈 칸 포함 1~4)만 남깁니다. 설정 원본, 이름, 기타 설정, 보낸 명령은 제외합니다. |

상태 처리 결과(`result`)는 값을 반영하면 `applied`, 값이 잘못됐으면
`invalid`입니다. 조회 중 유효한 알림을 받으면 `superseded`, 재조회 응답이
왔을 때 HA 이동이 진행 중이면 `moving`으로 표시하고 응답을 건너뜁니다.
시간이 초과돼 응답이 없으면 수신 기록도 없습니다.

**기록** 화면에는 과거 속성이 일부만 보일 수 있습니다. 센서 설정에서 엔티티
ID를 복사하고 [이력 API](https://contributors.home-assistant.io/core/internals/rest-api/#get-apihistoryperiodtimestamp)로
모든 행과 전체 속성을 조회하십시오. 시작·종료 시각은 ISO 8601 형식으로
적어 URL 인코딩하고 `minimal_response`와 `no_attributes`는 뺍니다.

```text
GET /api/history/period/<start>?filter_entity_id=<entity_id>&end_time=<end>&significant_changes_only=0
```

첫 행에는 조회 시작 전의 마지막 상태가 포함될 수 있습니다. 수신 건수를 셀 때
`attributes.observed_at`이 조회 범위에 드는지 확인하십시오. 통합 구성요소가
받은 시각(UTC)이므로 실제 책상 동작보다 늦을 수 있습니다. 높이·속도·연결
상태 변화와 대조하십시오. 사건 엔티티의 상태는 HA에 기록한 시각이며 재시작
후에는 마지막 사건이 복원될 수 있습니다.

시작 중에는 최근 수신 32건만 대기합니다. 이 한도를 넘으면 남은 첫 행에
누락 건수(`startup_dropped`)를 표시합니다. 첫 조회가 실패해 센서가 등록되지
않으면 초기 기록이 빠질 수 있습니다. 센서를 꺼 둔 동안의 수신은 다시 켜도
나타나지 않습니다. Recorder의 제외 설정과 보관 기간에 따라 이력이 제한됩니다.

**개인정보 주의** — 상태 원본과 **미해석 신호**에는 식별 정보가 섞일 수
있습니다. 미해석 신호는 1~8바이트이면 16진수로, 더 길면 길이만 저장합니다.
상태·이력·백업을 열람하는 사람에게 이 값들이 보일 수 있습니다. 통합 구성요소의
로그와 활동 요약에는 신호 원문을 넣지 않습니다. HA Core나 Bluetooth 디버그
로그에는 속성이나 통신 내용이 포함될 수 있으니 공유하기 전에 민감한 정보를
가리십시오.

## Key lock 옵션

이 설정은 실제 DPI 패널의 키 잠금 동작을 구성합니다. Home Assistant 사용자 인증
또는 access-control 기능이 아닙니다.

- **키 잠금**은 DPI 패널의 키 잠금을 켜거나 끕니다.
- **키 잠금 시간**은 실제 패널의 마지막 입력 후 3초, 6초 또는 10초 뒤에
  잠금이 활성화되도록 설정합니다.
- **키 잠금 방식**이나 **키 잠금 시간**을 선택하면 **키 잠금**도 함께 켜집니다.
- **Double tap**은 DPI를 두 번 눌러 잠금을 해제한 다음 패널을 기울여 책상을
  움직이는 방식입니다.
- **Double tap, second press to drive**는 두 번 누르는 동작으로 잠금을 해제하고
  두 번째 누름으로 높이 조절을 시작하는 방식입니다.
- **Press connect button, double-tap the DPI, then tilt**는 Connect 버튼을
  누르고 DPI를 두 번 누른 다음 패널을 기울여 높이를 조절하는 방식입니다.

## 표시 높이 보정

책상이 정지한 상태에서만 다음 절차를 사용하십시오.

1. 줄자로 책상의 현재 실제 높이를 측정합니다.
2. **측정 높이** 엔티티를 해당 실제 측정값으로 설정합니다.
3. **측정 높이 적용**을 누릅니다.

**측정 높이**를 설정하면 보류 중인 값만 저장되며, 버튼을 누르기 전에는 보정이
적용되지 않습니다. **측정 높이 적용은 표시되는 현재 높이, 목표 높이 및 프리셋
높이에 사용하는 높이 보정을 변경합니다. 실제 움직임의 상한 또는 하한을
설정하거나 변경하지 않습니다.**

## 제한 사항

- 설정 가능한 움직임 상한 및 하한은 **구현되어 있지 않으며** 계속 검토
  중입니다.
- 위 엔티티로 표현되는 LINAK DPI1C 동작만 지원합니다.
- Bluetooth 통신 거리, 무선 간섭, 프록시 기능 및 다른 연결의 점유 상태에 따라
  신뢰성이 달라질 수 있습니다.
- 높이를 인치나 밀리미터로 표시하도록 설정한 책상은 테스트하지 않았습니다.

## Reminder automation

이 통합 구성요소에는 DPI/Desk Connect의 앉기/서기 Reminder 기능은 구현되어
있지 않습니다. 기본 제공 Reminder entity나 scheduler도 없습니다. 대신 Home
Assistant의 기본 automation으로 대체해 사용하십시오. 설정 형식은
[Home Assistant automation 문서](https://www.home-assistant.io/docs/automation/yaml/)를
참조하십시오.

알림이나 사용자가 확인한 후 행동하는 안내를 권장하며, 이 프로젝트는 사람이 없는
상태에서 책상을 움직이는 automation을 권장하지 않습니다.

### 목표 높이 예제

[목표 높이 Reminder](examples/desk_reminder_target_height.yaml)

```yaml
# Replace both example entity IDs with your own.
# Verify that 110.0 is a safe height within your desk's range before enabling.
# Desk motion can start right away or several seconds after this action runs; stay with the desk and
# keep the movement path clear.
# The pressure sensor does not prove the movement path is clear.
- alias: "Desk - raise after 30 minutes seated"
  description: "Raise the desk after the pressure sensor remains on for 30 minutes."
  triggers:
    - trigger: state
      entity_id: binary_sensor.desk_pressure_sensor
      to: "on"
      for:
        minutes: 30
  actions:
    - action: number.set_value
      target:
        entity_id: number.desk_target_height
      data:
        value: 110.0
  mode: single
```

### 프리셋 예제

[프리셋 Reminder](examples/desk_reminder_preset.yaml)

```yaml
# Replace both example entity IDs with your own.
# Verify preset 2 already exists and is safe before enabling this automation.
# Desk motion can start right away or several seconds after this action runs; stay with the desk and
# keep the movement path clear.
# The pressure sensor does not prove the movement path is clear.
- alias: "Desk - move to preset 2 after 30 minutes seated"
  description: "Move the desk to preset 2 after the pressure sensor remains on for 30 minutes."
  triggers:
    - trigger: state
      entity_id: binary_sensor.desk_pressure_sensor
      to: "on"
      for:
        minutes: 30
  actions:
    - action: button.press
      target:
        entity_id: button.desk_preset_2
  mode: single
```

**경고:** 두 예제 모두 책상을 실제로 움직입니다. 예제 엔티티 ID를 바꾸고 목표
높이 또는 프리셋이 안전한지 확인하며 이동 경로를 비운 뒤, 둘 중 하나만 선택해
활성화하십시오. 두 예제를 모두 활성화하면 같은 트리거에서 두 개의 이동 명령이
실행될 수 있습니다. 알림만 보내는 자동화가 여전히 권장됩니다.

Reminder에서 `for: 30 minutes`를 사용하면 Home Assistant를 다시 시작하거나 자동화를 다시 불러올 때
대기 중인 `for` 시간이 초기화됩니다. 이는 공식
[자동화 트리거 문서](https://www.home-assistant.io/docs/automation/trigger/#holding-a-state-or-attribute)에
설명되어 있습니다. 이 상황에서도 타이머가 유지되어야 한다면
`input_datetime`과 같은 영구 저장 기한을 사용하십시오.

## 문제 해결

- **복사 후 통합 구성요소가 표시되지 않음:** 최종 경로가
  `/config/custom_components/linak_dpi1c/manifest.json`인지 확인하고 Home
  Assistant를 다시 시작한 뒤 브라우저를 강력 새로 고침합니다.
- **책상이 검색되지 않음:** 책상을 깨우고 광고 중인지 확인한 다음
  **설정 → Bluetooth**에서 활성 연결을 지원하는 Proxy가 통신 범위 안에 있는지
  확인합니다.
- **연결할 수 없음:** LINAK 앱 또는 다른 Bluetooth 클라이언트를 닫고,
  Proxy를 더 가까이 옮기고, 활성 연결을 지원하는지 확인한 뒤 다시 시도합니다.
- **엔티티를 사용할 수 없음:** **Bluetooth 연결**을 켜고 Bluetooth Proxy가 온라인
  상태로 통신 범위 안에 있는지 확인합니다. 연결이 끊기면 10초 뒤에 한 번, 그
  뒤로는 5분마다 다시 연결합니다. 바로 시도하려면 통합 구성요소를 다시
  불러옵니다.
- **움직임이 시작되지 않거나 중간에 멈춤:** 장애물을 제거하고 명령 전송을
  중지한 뒤 실제 패널로 책상이 정상 작동하는지 확인하고 Home Assistant 로그를
  검토합니다. 책상의 안전 동작을 우회하지 마십시오.

진단할 때는 `custom_components.linak_dpi1c`의 디버그 로깅을 켜고 문제를 한 번
재현한 다음 디버그 로깅을 끄십시오. 로그를 게시하기 전에 Bluetooth MAC 주소,
IP 주소, 프록시 이름/세부 정보, 위치, 계정 정보, 자격 증명 및 기타 식별 정보를
가리십시오. 민감한 문제는 [SECURITY.md](SECURITY.md)를 따르십시오.

## 브랜드 자산과 상표

Home Assistant는 공식
[브랜드 이미지 문서](https://developers.home-assistant.io/docs/core/integration/brand_images/)에
설명된 대로 `brand/` 디렉터리에 있는 사용자 지정 통합 구성요소의 로컬 이미지를
지원합니다. 포함된 파일 4개(`icon.png`, `icon@2x.png`, `logo.png`,
`logo@2x.png`)는 `home-assistant/brands`의
[`fa9c9089973df410fd2abed51fa7d9b54617e913` 커밋](https://github.com/home-assistant/brands/tree/fa9c9089973df410fd2abed51fa7d9b54617e913/core_integrations/linak)에
있는 LINAK 파일과 SHA-256 기준으로 바이트 단위까지 동일합니다.

LINAK 명칭, 로고, 상표 및 브랜드 자산의 소유권은 LINAK A/S에 있습니다. 이러한
자산은 호환 하드웨어를 식별하기 위한 용도로만 포함되며 보증을 의미하지 않고, 이
저장소의 MIT 라이선스로 사용 권한이 부여되지 않습니다. Home Assistant 명칭과
표장의 소유권은 해당 권리자에게 있습니다. [NOTICE.md](NOTICE.md)를
참조하십시오.

## 라이선스

통합 구성요소 코드는 위의 별도 브랜드 자산 고지를 조건으로
[MIT License](LICENSE)에 따라 사용할 수 있습니다.
