# FDS 삽도

FDS(Fire Dynamics Simulator) 5·6 결과를 읽어 보고서에 넣을 평면도와 세로 단면도를 그리는 프로그램입니다.
Smokeview 없이 `.smv`와 `.sf` 파일을 직접 읽으며, 원본 결과 파일은 바꾸지 않습니다.

![프로그램 화면](docs/screen.png)

## 할 수 있는 것

- 풍속, 온도, 가시거리, CO, CO₂, O₂ 등 저장된 단면 슬라이스를 색으로, 기류 방향을 화살표로 표시
- 여러 시각과 여러 결과를 같은 색 범위로 한 번에 저장하거나 한 장에 모아 비교
- SURF 이름별로 제트팬, 급기, 배기, 화점, 개구부, 벽, 기둥을 다른 색으로 표시
- 기준선(예: 60 ℃, 가시거리 5 m)과 측정점 이름 표시
- 미리보기에서 마우스로 끌어 확대 영역 선택
- PNG, PDF, SVG 저장 (가로 cm, dpi 지정)
- UTF-8과 CP949 한글 이름 모두 지원

| 기류와 확대도 | 결과 비교 |
|---|---|
| ![기류 평면도](docs/example_airflow.png) | ![온도 비교](docs/example_compare.png) |

그림은 시험용으로 만든 지하주차장 모델입니다.

## 실행

Python 3.10 이상이 필요합니다.

```bash
pip install numpy matplotlib
python app.py
```

Windows에서 `build_exe.bat`을 실행하면 파이썬 없이 쓰는 `dist\FDS_Sapdo\FDS_Sapdo.exe`가 만들어집니다.

FDS 입력 파일에 그리려는 위치의 `&SLCF`가 있어야 하고, 화살표에는 `VECTOR=.TRUE.`가 필요합니다.

```
&SLCF PBZ=1.8, QUANTITY='VELOCITY', VECTOR=.TRUE. /
```

자세한 사용법과 주의할 점은 [사용법.txt](사용법.txt)에 있습니다.

## 파일

| 파일 | 내용 |
|---|---|
| `app.py` | 화면 |
| `figure.py` | 그림 그리기, 물리량별 기본 색과 기준선 |
| `fds_data.py` | `.smv`, `.sf` 읽기 |

## 주의

기준선의 처음 값은 흔히 쓰는 인명안전기준 값입니다. 대상물의 용도에 맞는지 직접 확인하고 쓰세요.
3차원 슬라이스, 경사 지형 슬라이스, smokezip으로 압축한 파일은 읽지 않습니다.

`fonts`의 나눔고딕은 [SIL Open Font License 1.1](fonts/OFL.txt)을 따릅니다.
