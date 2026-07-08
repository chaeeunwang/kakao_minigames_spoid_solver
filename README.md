# 카카오톡 색 맞추기 미니게임 자동 보조

Android 휴대폰을 PC에 연결한 뒤 ADB로 화면을 캡처하고 드래그 입력을 보내는 스크립트입니다.

스크립트는 매 라운드마다 `정답` 아래 색을 읽고, 색지도 핀 안쪽의 현재 색을 읽은 다음, 정답에 가까워지도록 핀/색지도를 여러 번 보정 드래그합니다.

## 현재 권장 실행 명령

```powershell
cd C:\Users\LG\OneDrive\문서\spoid
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --direct-moves 5 --direct-settle 0.04 --target-score 180
```

이 설정이 현재 가장 잘 맞은 값입니다.

## 중요한 사용 팁

이 스크립트는 완전 자동으로 아무 위치에서나 정답색을 100% 찾아가는 방식보다는, 사람이 먼저 대략 비슷한 색 근처로 핀을 옮겨둔 상태에서 실행할 때 훨씬 잘 맞습니다.

추천 흐름:

1. 미니게임을 켭니다.
2. 첫 라운드가 시작되면 손으로 핀을 정답색과 어느 정도 비슷한 색 근처로 옮깁니다.
3. 바로 위 권장 명령어를 실행합니다.
4. 스크립트가 5라운드 동안 2와 같이 핀 내부 색을 계속 보정합니다.

이유:

- 게임의 색지도는 전체 지도가 한 화면에 보이는 구조가 아니라, 핀 주변 일부 영역만 보이는 구조입니다.
- 너무 먼 색에서 시작하면 현재 보이는 영역만으로 전체 색지도 위치를 정확히 추정하기 어렵습니다.
- 사람이 먼저 근처까지 옮겨주면, 스크립트가 남은 오차를 빠르게 줄이는 데 훨씬 안정적입니다.

## 준비

1. Android Platform Tools를 설치합니다.
2. `adb.exe` 위치가 `C:\platform-tools\adb.exe`인지 확인합니다.
3. 휴대폰에서 개발자 옵션을 켭니다.
4. USB 디버깅을 켭니다.
5. 휴대폰을 USB로 PC에 연결합니다.
6. 휴대폰에 뜨는 USB 디버깅 허용 팝업을 승인합니다.

연결 확인:

```powershell
& "C:\platform-tools\adb.exe" devices
```

`device`로 표시되면 정상입니다.

## Python 패키지

필요하면 설치합니다.

```powershell
pip install -r requirements.txt
```

## 자주 조정하는 옵션

보정 횟수를 늘리고 싶을 때:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --direct-moves 6 --direct-settle 0.04 --target-score 180
```

너무 느릴 때:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --direct-moves 4 --direct-settle 0.03 --target-score 220
```

드래그가 잘 안 먹을 때:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --drag-ms 160
```

방향이 반대로 가는 것 같을 때:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --drag-mode pin
```

이동량이 부족할 때:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --endpoint-clamp screen
```

라운드 전환이 늦을 때:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --min-round-delay 0.2 --next-round-wait 2.4 --round-poll 0.025
```

## 디버그

실행 중 어떤 영역을 잡는지 이미지로 저장하려면:

```powershell
python kakao_color_solver.py --adb "C:\platform-tools\adb.exe" --mode direct --rounds 5 --direct-moves 5 --direct-settle 0.04 --target-score 180 --debug-dir debug_color_solver
```

저장된 이미지는 `debug_color_solver` 폴더에서 확인할 수 있습니다.

스크린샷 파일 하나만으로 탐지 테스트:

```powershell
python kakao_color_solver.py --image phone_screen.png --mode direct --debug-dir debug_color_solver
```

## 현재 한계

- ADB 화면 캡처가 느리면 3초 안에 보정 횟수를 많이 넣기 어렵습니다.
- 시작 색이 정답과 너무 멀면 전체 색지도 추정이 틀어질 수 있습니다.
- 그래서 사람이 먼저 어느 정도 비슷한 색 근처로 옮긴 뒤 실행하는 방식이 가장 안정적입니다.

