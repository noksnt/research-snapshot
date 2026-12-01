# research-snapshot

研究で使用するファイル群を記録・保存する独立した Python ライブラリ（v0.1.0）。
Git、HTCondor、研究プロジェクト、実行環境管理、Provenance には依存しない。
Python 3.10 以上を対象とし、実行時の外部依存パッケージはない。

## 目的と対象範囲

- Copy: ファイルの実体と内容の記録を保存する。
- Reference: 実体をコピーせず、相対パス・サイズ・SHA-256 を記録する。
- 必要なときだけ、保存した記録とファイルの実体を照合する。

解析の起動・実行履歴、ストレージの登録、転送、重複排除、依存関係の自動検出、
圧縮、Git 連携は対象外。別プロジェクトからこのライブラリを利用する想定である。

## インストールとテスト

ZIP を任意の開発用ディレクトリに展開し、`research-snapshot` に移動する。

```bash
cd research-snapshot
uv venv
uv pip install -e .
uv run --no-sync python -m unittest discover -s tests -v
```

uv を使用しない場合（macOS/Linux）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
```

Windows の PowerShell では仮想環境を有効にする代わりに、直接 `.venv\Scripts\python.exe` を使ってもよい。
ビルドには setuptools が必要（通常は pip / uv が解決する）。ライブラリ自体の実行には標準ライブラリだけを使用する。

既存の研究 Notebook から利用する場合は、Notebook が使用している Python 環境にインストールする。
uv 管理下の研究プロジェクトに依存関係として登録する場合は、そのプロジェクトのルートで以下を実行する。
（`pyproject.toml` と `uv.lock` が更新される。）

```bash
uv add --editable /absolute/path/to/research-snapshot
```

## 使い方

### 1. Copy: 解析コードの保存

```python
from pathlib import Path
from research_snapshot import snapshot, load_snapshot, verify

# 研究リポジトリのルートで実行する例。必要に応じて変更。
project_root = Path.cwd()

code = snapshot(
    root=project_root,
    paths=["common/", "eeg_refactor/models/"],
    destination=project_root / "snapshots/glmm_code_001",
    mode="copy",
)
print(code.manifest_path)
print(code.files_root)
```

保存先は存在しないディレクトリを指定する。既存スナップショットは上書きしない。
元ファイルを書き換えても、保存された Copy には反映されない。

### 2. Reference: 大きなデータの記録

```python
data = snapshot(
    root="/Volumes/KIOXIA/cup_eeg/data",
    destination=project_root / "snapshots/cup_eeg_data_v001",
    mode="reference",
)
```

この例は元データ全体（現在の研究環境では約 265G）を一度読み込んで SHA-256 を計算する。
大容量 HDD/SSD の実測速度によって所要時間は変わる。最初の動作確認には小さなディレクトリを使うこと。
Reference はファイルの実体を保存しないため、元データの保全は利用者が担当する。

### 3. 読み込み・検証

```python
saved = load_snapshot(project_root / "snapshots/glmm_code_001")
report = verify(saved)
print(report.ok)
print(report.missing, report.changed, report.unexpected)
```

`load_snapshot()` は JSON を読み込むだけで、ファイル実体を再検証しない。
`verify()` は明示的に呼び出したときだけ全対象ファイルを照合する。

Reference のデータを別の場所へコピーした場合は、移動先を `root` に指定する。
例えば Windows 側で、スナップショットの manifest を別途持ち込んで実行する：

```python
saved = load_snapshot("D:/senta/work/snapshots/cup_eeg_data_v001")
report = verify(saved, root="D:/senta/work/eeg_data")
print(report.ok)
```

上記の Windows パスは例。ファイル実体は事前に配置済みである必要がある。
`source_root` は取得元の履歴であり、別環境で使える保存先を意味しない。

## 公開 API

| 関数 | 説明 |
| --- | --- |
| `snapshot(*, root, destination, paths=(".",), mode="copy", exclude=())` | 新規スナップショットを作成し `Snapshot` を返す |
| `load_snapshot(directory)` | `snapshot.json` を読み込み `Snapshot` を返す |
| `verify(snap, *, root=None)` | `VerificationResult` を返す。Copy は保存済み `files/`、Reference は取得元を既定とする |

`paths` と `exclude` は `root` からの相対パスのリスト。ファイル名またはディレクトリ名を指定する。
ディレクトリは配下全体を対象とする。指定なしの場合は `root` 全体。重なる選択は重複計上しない。
除外指定も相対パスの完全一致またはその配下に適用する。glob は使用しない。

```python
snapshot(
    root=project_root,
    paths=["emg_refactor/"],
    exclude=["emg_refactor/correlation_results/",
             "emg_refactor/results_previous/"],
    destination=project_root / "snapshots/emg_example",
)
```

これは除外方法の例であり、既存の EMG リポジトリを完全に選別する設定ではない。
必要なファイルだけを明示指定するほうがよい場合もある。

`Snapshot` は `directory`, `name`, `created_at`, `mode`, `source_root`, `paths`, `exclude`, `files` を保持する。
`manifest_path` と `files_root` で関連パスを取得できる。`files` は `FileRecord` のタプル。
`VerificationResult` は `ok`（真偽値）、`missing`、`changed`、`unexpected`（相対パスのタプル）を提供する。
読み取りエラー、未対応ファイル、存在しない検証ルートなどは例外となる。
`unexpected` は選択範囲内の追加ファイルを意味し、選択外や除外済みのファイルは検査しない。

## 保存形式（schema_version: 1）

```text
snapshots/
├── glmm_code_001/
│   ├── snapshot.json
│   └── files/
│       ├── common/
│       └── eeg_refactor/models/
└── cup_eeg_data_v001/
    └── snapshot.json
```

両方式で同じ JSON スキーマを使用する。例：

```json
{
  "schema_version": 1,
  "name": "glmm_code_001",
  "created_at": "2026-11-24T11:00:00+00:00",
  "mode": "copy",
  "source_root": "/path/to/research",
  "paths": ["common", "eeg_refactor/models"],
  "exclude": [],
  "files": [
    {"path": "common/paths.py", "size": 731, "sha256": "..."}
  ]
}
```

上記ハッシュは省略表示。実際は小文字16進64文字。時刻は UTC。ファイル一覧は相対パス順で記録する。
`paths` と `exclude` を残す理由は、後から対象範囲内に追加されたファイルも検出できるようにするため。

Copy ではコピー先の実体からハッシュを計算し、保存された内容を記録する。元ファイルとの二重ハッシュ照合は行わない。
Reference では元ファイルを読み込む。ハッシュ計算は 1 MiB 単位なので、ファイル全体をメモリに読み込まない。
マニフェストは最後に確定する。通常の例外時は作成中の保存先を削除する。
プロセスの強制終了などでは不完全な保存先が残る可能性がある。その場合は内容を確認して手動で削除するか、別名で作成する。

## 初期版の制約

- 通常のファイルとディレクトリのみ対応。シンボリックリンクや Windows の reparse point（junction 等）は対象外。
  除外対象に指定したものは検査しない。リンクを含む選択はエラーになる。
- コピー時に空ディレクトリも作るが、ハッシュ・検証対象はファイルのみ。空ディレクトリの増減は検出しない。
- ファイル内容と相対パスを扱う。権限、実行ビット、所有者、ACL、拡張属性、更新時刻は保存・検証の対象外。
- 作成中・検証中に入力を書き換えないこと。同時変更に対するファイルシステムレベルの原子的スナップショットではない。
- 実行前に毎回検証する仕組みはない。Reference の変更・削除は利用者が防止する。
- Windows で使えないファイル名、大小文字衝突、Unicode の正規化差などの全ての移植性検査は実装していない。
  転送時には別プロジェクトで必要に応じて対応する。
- スナップショットの保存先は選択範囲内に置かない。ただし除外した場所には置ける。
- 既存の研究コードやデータは変更しない。作成先は利用者が明示して指定する。
- BagIt には準拠しない。単純な JSON 形式と標準ライブラリを採用した。

## 開発

```text
research-snapshot/
├── pyproject.toml
├── README.md
├── src/research_snapshot/
│   ├── __init__.py
│   └── core.py
└── tests/test_snapshot.py
```

単体テストは標準ライブラリ `unittest` を使う。実データは不要。
開発・テスト環境：Linux / Python 3.13.5。macOS・Windows 実機と Python 3.10–3.12 での実行は未確認。
