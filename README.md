# GNscript

Blender のジオメトリーノードを Python で記述し、JSON の中間表現（IR）を経由して実際のノードツリーを生成する仕組み。AI が書いて、検証して、直すループを回すことを目的にしています。

```
script.py (Python DSL) ──> IR (JSON) ──> 静的検証 ──> Blender でノード生成 ──> 統計・警告・プレビュー画像
                         ↑ AI が直接 JSON を書いてもよい
```

対象: Blender 5.2.2（`schema/gn_schema_5.2.json`）

## セットアップ

必要: Blender 5.1 以上。

1. GitHub の Code > Download ZIP でダウンロードし、置いておく場所に展開する（`git clone` でもよい）。
2. Blender で Edit > Preferences > Get Extensions > Repositories の「+」> Add Local Repository を選び、Directory に展開したフォルダの中の `blender` フォルダを指定する。
3. Add-ons で "GNScript Live" を有効にする。
4. オブジェクトを選び、Properties > Modifiers の GNScript > Load Script で `.py` を読み込む。例は `examples/` にある。

- 拡張機能は展開したフォルダから直接動く。フォルダを消したり移したりしないこと（移したら Repository の Directory を直す）。
- 更新は、展開したフォルダを新しい版で置き換える（`git pull`）。アドオンの UI の変更は Blender の再起動後に反映される。
- zip を展開せずに Install from Disk で入れることもできる（Repository は User Default を選ぶ）。この場合は更新のたびに入れ直す。ローカルリポジトリ方式と同時に入れないこと（同じ id が衝突する）。
- Blender 5.1 / 5.2 以外では、初回にノード情報（`schema/gn_schema_<版>.json`）を自動で作る。
- スクリプトの書き方は「使い方」「DSL の書き方」と `examples/` を参照。
- 開発者向けの CLI（Python 3.10 以上、依存パッケージなし）は「CLI」を参照。

## 使い方（人が書くとき）

1. `.py` を作る（`examples/` をコピーしてもよい）。最小の例:
   ```python
   from gnscript import Tree
   g = Tree("MyNodes")
   h = g.input("Height", "FLOAT", default=1.0)
   g.output("Geometry", g.cube(size=g.combine_xyz(1.0, 1.0, h)).mesh)
   ```
2. Blender でオブジェクトを選び、Properties > Modifiers の GNScript > Load Script で読み込む。
3. エディタで保存するたびにノードが作り直される（Auto Reload）。
   - `g.input` で作った入力はモディファイアに表示され、作り直しても値は保持される。
   - エラーはパネルに表示され、ノードは直前の状態のまま残る。

覚えておくこと:
- **Python はノードを組むだけで、計算はしない。** 変数に入るのはソケットへの参照で、値ではない。
  - 実行時の値による分岐は `g.switch(cond, a, b)`、繰り返しは `with g.repeat(...)` で書く。`if` / `for` は使えない。
  - `for` はノードを並べる（グラフの形を決める）ためには使える。
- ノード名やソケット名は `python tools/gn.py doc --search <語>`、`python tools/gn.py doc <ノード>` で調べる。
- スクリプト内で `bpy` は使えない（読み込み時に拒否される）。
- 生成されたノードを手で編集しても、次の再読み込みで上書きされる。手で編集したいときは Detach で切り離す。

### 自分のツリーで使うノード（ライブラリ）

スクリプトをモディファイアではなく**ノード**として読み込み、手で組んだツリーの中で使えます。
保存するとそのノードだけ作り直され、自分のツリーのリンクと値はそのまま残ります。

1. Node Editor > Sidebar > GNScript で読み込む（モディファイアは変更しない）。
   - Load Script as Node: `.py` 1 つ。ファイル名がカテゴリ名になる。
   - Load Folder as Nodes: フォルダ内の `.py` をサブフォルダごとまとめて。フォルダ名がカテゴリ名になる。
     `_` や `.` で始まるファイル・フォルダは読まない（補助モジュール置き場に使える）。
   - ノードが 1 つだけなら、今のツリーに置かれる。
2. Add メニュー（Shift+A）> GNScript > フォルダ > サブフォルダ… から置く。サイドバーの GNScript Library のボタンでも置ける。
   - サブフォルダはサブメニューになる。複数ノードを持つファイルは、ファイル名の見出しの下にまとまる。

1 ファイルで複数ノードを公開するときは `nodes = [a, b]`。なければ `main`、それもなければ最後の Tree が公開される。
それ以外の Tree は補助グループとして作られる。例: `examples/deform/`（`twist.py` は 1 ノード、`noise.py` は 2 ノード、`util/remap.py` はジオメトリを持たない値だけのノード）。
読み込んだノードはフェイクユーザー付きで、使っていなくても .blend に残る（不要なら Blender の Outliner などで外す）。
フォルダに後から追加したファイルは、Load Folder as Nodes をやり直すと読み込まれる（既存のノードは作り直されるだけで重複しない）。

## License

MIT

## 構成

| パス | 役割 | bpy |
|---|---|---|
| `tools/dump_schema.py` | Blender から全ノードのソケット・プロパティ・enum ごとの変化を書き出す（`gn.py dump-schema`） | 要 |
| `schema/gn_schema_5.2.json` | 上の出力（360 ノード） | - |
| `gnscript/schema.py` | スキーマ照会（別名、ソケット解決、シグネチャ表示） | 不要 |
| `gnscript/ir.py` | IR のデータ構造と JSON 入出力 | 不要 |
| `gnscript/dsl.py` | IR を組み立てる Python DSL | 不要 |
| `gnscript/zones.py` | Zone、Closure、Bundle など項目が可変のノードのソケットモデル | 不要 |
| `gnscript/validate.py` | IR の静的検証（ソケット有無、型、多重リンク、循環） | 不要 |
| `gnscript/blender_build.py` | IR → ノードツリー（自動レイアウト付き） | 要 |
| `tools/run_in_blender.py` | Blender 内でビルド、評価、レンダリング | 要 |
| `gnscript/live.py` | ホットリロードの中核（スクリプト実行、作り直し、変更監視） | 要 |
| `gnscript/schema_dump.py` | スキーマ書き出し（`tools/dump_schema.py` から利用） | 要 |
| `__init__.py`、`blender_manifest.toml` | Blender 5.x の拡張機能（リポジトリ全体が拡張機能。`blender/gnscript_live` は開発用ローダー）。モディファイアのパネル、オペレーター、監視タイマー | 要 |
| `tools/live_start.py` | `gn.py live` の起動スクリプト | 要 |
| `tools/gn.py` | CLI | 不要（build、live は Blender を起動） |

## CLI

```powershell
python tools/gn.py doc set_position noise_texture   # ノードのシグネチャ
python tools/gn.py doc --search noise               # ノード検索
python tools/gn.py doc --list                       # 全ノード別名
python tools/gn.py compile examples/wavy_grid.py -o out/wavy.ir.json   # Blender なしで検証
python tools/gn.py build examples/wavy_grid.py --base empty --render out/wavy.png --blend out/wavy.blend
python tools/gn.py dump-schema -o schema/gn_schema_X.json              # 別バージョン用スキーマ
```

環境変数: `GN_BLENDER`（Blender 実行ファイル）、`GN_SCHEMA`（スキーマ JSON）。

`build` が返すもの: 検証・ビルド時の issue、モディファイアのノード警告、メッシュ頂点・辺・面数、属性一覧、インスタンス数、バウンディングボックス、プレビュー PNG のパス。

## DSL の書き方

```python
from gnscript import Tree

g = Tree("WavyGrid")
size = g.input("Size", "FLOAT", default=4.0, min=0.1)      # グループ入力
grid = g.grid(size_x=size, size_y=size, vertices_x=80, vertices_y=80)
noise = g.noise_texture(vector=g.position(), scale=1.5)
offset = g.combine_xyz(z=(noise.factor - 0.5) * 0.8)       # 演算子 → Math ノード
g.output("Geometry", g.set_position(grid, offset=offset))  # グループ出力
main = g                                                   # build 対象（省略時は最後の Tree）
```

- `g.<別名>(...)`: ノード追加。別名はノードラベルの snake_case 表記（`gn.py doc --list` で一覧）。`g.node("GeometryNodeSetPosition", ...)` も可。
- キーワード引数: ノードのプロパティ（`operation="SINE"`）か入力ソケット（名前・識別子どちらでも、大文字小文字・空白は無視）。
- 位置引数の文字列が enum 値ならプロパティになる（位置はどこでもよい）: `g.math("SINE", x)`、`g.store_named_attribute(geo, "INT", name="id", value=i)`。
- 残りの位置引数は、有効な入力ソケットに順番に入る。
- 型の合わない定数（BOOLEAN ソケットに文字列、FLOAT にベクトルなど）は compile 時にエラーになる。
- 出力: `node.mesh`、`node.out("UV Map")`、`node["Points"]`。ノードをそのまま値として使うと最初の有効な出力になる。`x, y, z = g.separate_xyz(v)` のように展開もできる。
- 演算子: `+ - * / ** %` と単項 `-` は Math、Vector Math（ベクトル×スカラーは SCALE）、Integer Math に変換。`< <= > >=` は Compare、`& | ^ ~` は Boolean Math に変換。`== !=` も Compare（数どうしは FLOAT と Epsilon 0.001、整数どうしは INT、ベクトルは要素ごと、文字列・オブジェクト・マテリアルなども）で、真偽値どうしは Boolean Math の XNOR / XOR。`None` との比較は Python のまま（`sock == None` は False）。ソケットを `if` や `and` / `or` で真偽値として使うとエラー（ツリーの中の選択は `g.switch`）。
- 複数入力ソケット（Join Geometry など）にはリストを渡す: `g.join_geometry([a, b])`。ソケットの中の並び（結合の順）はリストの順になる。
- 型の自動推論: Switch、Compare、Store Named Attribute などは、つないだソケットの型から `input_type` / `data_type` を自動で決める。明示指定があればそちらが優先。
- サブグループ: 別の `Tree` を作って `g.group(other, length=0.5)` で使う。
- 別ファイルのノード: `gnscript.use("pack.py")` でそのスクリプトを実行し、作られた Tree を受け取る。ノードを組み合わせたツリーを書くときに使う。

```python
import gnscript
from gnscript import Tree

pack = gnscript.use("pack")                 # このスクリプトからの相対パス。.py は省略できる
solver = gnscript.use("../rbd/solver.py")
g = Tree("My Setup")
geo = g.group(pack.main, geometry=g.input("Geometry"))
g.output("Geometry", g.group(solver.main, geometry=geo).geometry)
```

  - 返り値の `.main` と `.nodes` はライブラリと同じ規則（`nodes`、なければ `main`、なければ最後の Tree）。`used["Tree 名"]` で補助の Tree も取れ、`used.名前` でそのスクリプトのほかの変数も読める。
  - 同じファイルを何度 use しても実行は 1 回だけ（ツリーは重複しない）。互いに use し合うとエラーになる。
  - そのスクリプトのフォルダも、実行中は import の対象になる（`_rbd.py` のような補助モジュールが使える）。
  - ライブ環境では、use したファイルのツリーはそのファイルが持つグループに入る（ライブラリとして読み込んだノードと同じグループを共有し、コピーを作らない）。use したファイルを保存すると、それを使うスクリプトも作り直される。

## Zone

`with` ブロックで書く。ブロック内の `zone.<名前>` は Zone 入力ノードの出力（ループ変数）、`zone.set(...)` は Zone 出力ノードへの入力、ブロックの後の `zone.result.<名前>` は Zone の出力を表す。アイテム名はキーワード引数名から作られる（`point_count` → `Point Count`）。型は初期値から推論し、指定したいときは `typed("INT", 0)` を使う。

```python
# Repeat: 一度も set しなかったアイテムはそのまま次の反復へ渡る
with g.repeat(count, tower=block, top=block) as loop:     # loop.iteration も使える
    nxt = g.transform_geometry(loop.top, translation=(0, 0, 0.22))
    loop.set(tower=g.join_geometry([loop.tower, nxt]), top=nxt)
out = loop.result.tower

# Simulation: geometry の後ろに続く値アイテムは、そのジオメトリの属性として保持される
with g.simulation(points=start, velocity=(0.0, 0.0, 0.0)) as sim:   # sim.delta_time
    v = sim.velocity + g.combine_xyz(z=-9.8) * sim.delta_time
    sim.set(points=g.set_position(sim.points, offset=v * sim.delta_time), velocity=v)   # skip= も可

# For Each Geometry Element: キーワード引数は要素ごとに評価される入力アイテム
with g.for_each_element(points, domain="POINT", height=h, pos=g.position()) as fe:  # fe.index, fe.element
    fe.generate(bars=g.cylinder(radius=0.1, depth=fe.height).mesh)   # 要素ごとに生成して結合
    fe.main(double_height=fe.height * 2)                             # 元の要素側へ書き戻す
fe.result.bars, fe.result.geometry, fe.result.double_height

# Closure と Evaluate Closure: 両者のシグネチャ（名前と型）は一致させる
with g.closure(inputs={"x": "FLOAT"}, outputs={"y": "FLOAT"}) as f:
    f.set(y=f.x * k + 0.2)
r = g.evaluate_closure(f.result.closure, outputs={"y": "FLOAT"}, x=2.0)   # r.y
```

- 入れ子にできる。アイテム名が組み込みソケット（Iterations、Geometry など）と重なるとエラーになる。
- `g.repeat_input()` のように Zone のノードを直接作ることはできない（ペアリングを保証するため）。
- IR では、入力ノードの `paired_output` と、出力ノード（または Evaluate Closure 自身）の `items` で表す。アイテムのソケットは識別子が不安定なので名前で参照する。
- Simulation の確認は `gn.py build ... --frames 40` のように、フレームを 1 から順に進めてから計測する。

### 動的アイテムを持つノード

```python
# Capture Attribute: 複数のフィールドを今のジオメトリで評価して保持（名前付き属性不要）
cap = g.capture_attribute(geo, domain="POINT", next_position=p)    # cap.geometry, cap.next_position

# Menu Switch: キーワードがそのまま項目名。MENU のグループ入力をつなぐとモディファイアにプルダウンが出る
kind = g.menu_switch(g.input("Type", "MENU", default="Emit"), Emit=a, Volume=b)
kind.output   # 選ばれた項目の値（data_type は値から推論。明示も可）
kind.emit     # "Emit" が選ばれていれば True

# Index Switch: 位置引数の順に 0, 1, 2, ...
w = g.index_switch(g.index() % 3, 0.18, 0.12, 0.06)              # w.output
```

### Bundle（examples/bundle_settings.py）

名前付きの値をまとめて 1 本の BUNDLE ソケットで渡す。設定を作るノードと使うノードを分けるときに使う。

```python
b = g.combine_bundle(mass=1.0, geometry=geo, v=typed("VECTOR"))   # b.bundle。名前は書いたとおり
b = g.combine_bundle({"Point Count": 3})                           # 空白を含む名前は dict で
s = g.separate_bundle(b, mass="FLOAT", geometry="GEOMETRY")        # s.mass, s.geometry
s = g.separate_bundle(b)              # 同じツリーの combine_bundle から直接つなぐときは項目を省略できる
b2 = g.store_bundle_item(b, path="count", item=n)                 # 型（socket_type）はつないだ値から推論
n = g.get_bundle_item(b2, "INT", path="count").item                # 取り出す側は型を指定する
geo = g.set_geometry_bundle(geo, b2)                               # ジオメトリに持たせる
b3 = g.get_geometry_bundle(geo).bundle
```

- 項目名がそのままキーになる（Zone と違い `point_count` → `Point Count` の変換はしない）。Separate Bundle と Get Bundle Item はこの名前で探す。
- 型は値から推論する。指定したいときは `typed("INT", 0)`。
- Combine Bundle から Separate Bundle へ直接つないだとき、名前や型が食い違う項目があると compile で警告する（無い項目は型の既定値になる）。
- グループの入出力にも使える: `g.input("Settings", "BUNDLE")`。

### Color Ramp / カーブ（examples/ramp_curve_bars.py）

```python
g.color_ramp(x, stops=[(0, (0, 0, 1)), (1, (1, 0, 0, 1))], interpolation="EASE")   # 色は RGB か RGBA
g.float_curve(value=x, points=[(0, 0), (0.4, 0.9, "VECTOR"), (1, 1)])            # (x, y[, handle])
g.rgb_curves(color=c, c=[...], r=[...], g=[...], b=[...])   # 省略したチャンネルは恒等
g.vector_curves(vector=v, x=[...], y=[...], z=[...])
```

`clip=[min_x, min_y, max_x, max_y]`（`False` でクリップなし）。省略時は既定範囲を点が収まるよう広げる。

MENU 入力の既定値は、Menu Switch とつながって項目が決まった後にビルダーが設定する。

### 例: パーティクル（examples/particles_fall.py）

- モディファイアは空メッシュのオブジェクト（入れ物）に付ける。そのオブジェクト自身のジオメトリは使わない。
- **Type = Emit**: Emitter の表面から Rate 個/秒で発生し、Lifetime 秒で消える。
- **Type = Volume**: Emitter のメッシュの中を、間隔 2 × Radius の格子状パーティクルで満たし（最初のフレームのみ）、落とす。Jitter（0〜1）で格子点を各軸 ±Jitter × 間隔/2 の範囲でランダムにずらす（Seed で変わる）。発生も寿命による消滅もない。Emitter 自体は表示されたままなので、必要なら非表示にする。
- **リンク（Vellum の距離拘束のようなもの）**: Volume で Connect をオンにすると、最初のフレームで隣接する粒子（軸 6 方向＋面の対角 12 方向）をつなぐ。
  - 拘束は反復ごとに解く（平均化 Jacobi）。正味で動いた分を速度に変える（PBD）。
  - 硬さはおおむね Substeps × Iterations で決まる。例: 4 × 16 でぷるぷるのゼリー、8 × 24 でほぼ形を保つ。Link Stiffness で柔らかくできる。
  - Break Stretch を超えて伸びたリンクは切れる（例: 0.25 で、着地の衝撃で割れる）。Show Links でリンクを線として表示する。
  - Emit モードではリンクを作らない（粒子の増減で番号が変わるため）。
- **摩擦（クーロン摩擦）**: Friction は物体との摩擦、Particle Friction は粒子同士の摩擦（どちらも既定 0.5）。
  - 接線方向の速度は「摩擦係数 × 法線方向の衝撃」まで減る。遅い滑りは止まる（静止摩擦）。
  - 角度 a の斜面では、Friction > tan(a) で止まる（30° なら 0.58）。
  - 以前の「接触ごとに一定割合を減らす」方式（既定 0.1）から変えたため、同じ値でも挙動は変わる。
- **粘性**: Viscosity（0〜1）。毎ステップ、近傍（最大 6 個）の速度の重み付き平均へ寄せる。
- **Substeps**: 1 フレームを分割して計算する。速い衝突や硬いリンクに必要。
- **視覚化**: パーティクルに色属性 `color` を書き出す。
  - Display: Speed / Age はヒートマップ（青→赤）、Direction は速度の向きを RGB で、Plain は灰色。
    - Speed は Display Max（m/s）で赤になる。Age は Lifetime を基準にする。
  - Show Velocity: 速度方向の線（細いメッシュの管、長さ = 速さ × Velocity Scale）を追加する。
  - 色を見るには、Material 入力に Attribute ノード（名前 `color`）を使ったマテリアルを指定する。テスト用シーンは自動で作る。
- 確認用シーン: `blender -b --python tools/scenes/particles_scene.py -- [--volume] [--lens 80] [--set "Display=Age"] [--set "Show Velocity=1"]`
- ノード構成: 処理ごとに `PS ...` という名前のノードグループに分けて入れ子にしている（スクリプト冒頭に構成図がある）。
  - メインの ParticleSim は約 30 ノード。各グループの中身は数個〜30 ノード程度。
  - 方向ごとに同じ処理を繰り返す部分（リンク 18 方向、粘性 6 方向）は、1 方向分を小さなグループにして並べている。属性名は文字列入力で渡す。
  - ホットリロードしてもグループは増えない。メインの名前と所有者で管理している。

## ライブ環境（モディファイアからスクリプトを読み込み、ホットリロード）

起動中の Blender で、モディファイアにスクリプトを読み込ませます。`.py` を保存するたびにノードグループが作り直されます。

```powershell
python tools/gn.py live examples/wavy_grid.py      # Blender を起動し、新しいオブジェクトにスクリプトを読み込む
python tools/gn.py live --blend my_scene.blend     # 既存の .blend を開く（アドオンだけ有効化）
```

### 開発用のインストール

「セットアップ」のローカルリポジトリ方式がそのまま開発用になる（リポジトリの編集が即時反映）。
`blender/gnscript_live` はリポジトリのルートを読み込むだけのローダー（`blender_manifest.toml` はルートと同じ内容に保つ）。

リンクを作れるドライブなら CLI でも入れられる（exFAT は不可）:

```powershell
python tools/gn.py install              # user_default にジャンクション / シンボリックリンク
python tools/gn.py install --copy       # 単なるコピー（編集後は入れ直し）
python tools/gn.py install --uninstall
```

- `gn.py live` は、有効な GNScript Live（どのリポジトリでも）があればそれを使い、なければリポジトリから直接登録します。

- **Properties > Modifiers > GNScript**: Load Script で `.py` を選ぶと、アクティブな Geometry Nodes モディファイア（なければ追加）にノードグループが入ります。同じパネルに Auto Reload、Reload、Open Source（外部エディタで開く）、Detach（ソースとの紐付けを解除して通常のグループに戻す）と、状態・エラーの表示があります。
- **Node Editor > Sidebar > GNScript**: スクリプトをノードとして読み込む（下記）。編集中のツリーがスクリプト製なら、その状態表示と Reload などもここに出ます。
- ソースのパスはノードグループに保存されます（.blend を保存していれば `//` からの相対パス）。同じスクリプトを別のオブジェクトで読み込むと、同じグループを共有します。
- 作り直しても**インターフェースの識別子を保つ**ので、モディファイアに入れた値は残ります。新しく増えた入力は既定値で初期化されます。
- スクリプトのエラーや検証エラーのときは**前のツリーをそのまま残し**、パネルにエラー（該当行と候補）を表示します。
- `gnscript` ライブラリ自体を編集した場合も、自動で読み込み直してから作り直します。
- 補助グループ（`g.group()` で使うもの）は、どのスクリプトが作ったものかを記録しています。同じ名前の無関係なグループがあっても上書きせず、`Spike.001` のように別名で作ります。
- 実行中の Blender のバージョンに合うスキーマ（`schema/gn_schema_<ver>.json`）がなければ、初回に自動で生成します。
- 生成されたツリーを手で編集しても、次のリロードで上書きされます。手で編集を続けたいときは Detach してください。
- 読み込めるのは gnscript のスクリプト（`gnscript` を import して Tree を組み立てるもの）だけです。`bpy` や `bmesh` を import している Blender スクリプトは、開いているファイルを書き換えてしまうので、実行せずにエラーにします。
- テスト用シーンを作る Blender スクリプトは `tools/scenes/` にあり、`blender -b --python tools/scenes/particles_scene.py` のように実行します（パネルからは読み込みません）。どれも新しいシーンを作るだけで、既存のオブジェクトには触れません。

## AI に書かせるときの手順

1. `gn.py doc <ノード>` でシグネチャを確認する（5.x でソケット名が変わっているものがある。例: Noise の出力は `Factor`）
2. スクリプトを書き、`gn.py compile` で静的エラーを潰す
3. `gn.py build --render` で実行し、警告・統計・画像を見て直す

## 未対応・今後

- Format String などの動的アイテム
- 既存ノードツリー → DSL の逆変換（既存の .blend を例題にする、往復編集）
- モディファイアのグループ入力に値を渡してビルドする（`--set Size=3` など）
- MCP 化（AI から起動中の Blender に直接送り、ビューポートのスクリーンショットを受け取る）
- アセットライブラリへの書き出し（`mark_as_asset`、カタログ）
- スクリプトが import する補助モジュールの変更監視（今は本体の `.py` と gnscript ライブラリのみ）
