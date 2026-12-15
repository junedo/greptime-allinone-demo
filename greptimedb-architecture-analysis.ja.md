# ワイドテーブルから横断分析まで

Architecture analysis · GreptimeDB v1.3.2

GreptimeDB の固定バージョンのソースコードと注文処理デモを使い、1 件のメトリクスサンプル、1 件のスパン、1 件のログが、書き込みプロトコルからストレージへどう流れ、メタデータによるルーティングと SQL を通じてどう一つの調査につながるかを追います。

- オープンソースの Community Edition v1.3.2
- Rancher Desktop：1 Frontend / 1 Metasrv / 2 Datanode
- ソースコード・実測・推論を区別して記載
- 2026-12-13 · ローカルでの読み取り専用検証

## 3 つの実測結果

- **1,383 → 3** — 今回のカタログにある論理メトリクステーブル数 → 共有物理メトリクステーブル数
- **16 → 1** — 同じ時間範囲でトレース ID を指定した際の、計画上の対象 Region 数
- **10 / 2** — トレース例のスパン数 / 照合できた業務イベント数

## 目次

- [01 アーキテクチャ概要](#01-all-in-one-が統一するのはテーブルモデルと実行スタックでありすべてのデータを一つのテーブルに入れるわけではない)
- [02 2 種類のワイドテーブル](#02-2-種類のワイドテーブル1-行で文脈を保持する方式と複数テーブルで物理列を共有する方式)
- [03 Mito のストレージ](#03-mitowal-とメモリから読み取り範囲を絞れる列指向ファイルまで)
- [04 メタデータの構造](#04-3-種類のメタデータを区別するetcdmetric-メタデータ-regionmito-manifest)
- [05 横断分析](#05-横断分析実行フレームワークは共有しデータの業務上の意味は区別する)
- [06 効率化と限界](#06-効率化の仕組みと確認が必要な最適化の効果)
- [07 再検証の手順](#07-現在のデモで再検証する手順)

## 01. All-in-One が統一するのはテーブルモデルと実行スタックであり、すべてのデータを一つのテーブルに入れるわけではない

GreptimeDB は各シグナルを、時間インデックス、タグ（Tag）、フィールド（Field）を持つテーブルとして表現します。**書き込みではシグナルに応じてテーブルとレイアウトを選び、読み取りでは共通の SQL 実行フレームワークで関連付けます。**ログとトレースはそれぞれ独立したイベントテーブルです。共有の物理ワイドテーブルを使うのは、数百から数千に及ぶ小規模なメトリクステーブルです。データの各バッチをどの Region に送るかはルーティングで決まり、Grafana やログの名前では決まりません。

**Frontend · プロトコルと計画**\
OTLP、Remote Write、SQL、PromQL。テーブルとパーティションルールを解決し、書き込みをグループ化してクエリを計画します。

**Metasrv · コントロールプレーン**\
テーブル定義、Region のルート、調整用の状態を etcd に保存します。ハートビートを受信し、無効化やライフサイクル管理の指示を送ります。

**Datanode · データプレーン**\
Region への書き込みとスキャンを実行します。Mito が WAL、メモリ、SST を管理し、その上で Metric Engine がメトリクスの物理ストレージを共有します。

**データと制御の流れ**

``` text
アプリ / メイン Collector ──OTLP──────────┐
運用メトリクス / メイン Collector ──OTLP──┼──→ Frontend ──パーティションとルーティング──→ Datanode
RustFS / 専用 Prometheus ─Remote Write────┘         │                                         ├─ ローカル WAL PVC
Grafana ──SQL / PromQL──────────────────────────────┘                                         └─ SST、インデックス、Manifest → RustFS S3
                                                    └···テーブルとルートのキャッシュ··· Metasrv → etcd
```

3 つの業務サービスのデータは `public` に、メインの Collector がスクレイプした運用メトリクスは `ops` に書き込まれます。RustFS のメトリクスは専用の Prometheus を経由して `rustfs` に書き込まれます。コンポーネントログは filelog または RustFS のネイティブ OTLP 経由で `public.demo_component_logs` に書き込まれます。専用の Prometheus は引き続き一時バッファリングとレコーディングルールの実行を担いますが、Grafana が最終的にクエリする際のデータソースではありません。詳しくは [デモの README](README.ja.md) を参照してください。

ソースコード：[行から Region へ](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/req_convert/common/partitioner.rs#L139-L155) · [Region からリーダーへ](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/write_dispatcher.rs#L603-L640) · [Metasrv の設計](https://docs.greptime.cn/contributor-guide/metasrv/overview/)

## 02. 2 種類のワイドテーブル：1 行で文脈を保持する方式と、複数テーブルで物理列を共有する方式

| シグナル / デモ | 1 行が表すもの | 列とキー | 物理レイアウト |
|----|----|----|----|
| ログ `demo_logs` / `demo_component_logs` | 1 件の OTLP LogRecord | ナノ秒精度の時間インデックス。本文、レベル、2 種類の ID はフィールドです。リソース、スコープ、ログの属性は JSON で保持します。ログの既定の TAG は `service_name` と `scope_name` で、コンポーネントログのテーブルでは `log_source` も抽出します。 | 2 つの独立した Mito 追記専用テーブル。本文には全文インデックス、`trace_id` には Bloom スキップインデックスがあります。 |
| Trace V1 `demo_traces` | 1 件のスパン（トレース全体ではない） | ナノ秒精度の開始・終了時刻、所要時間、親子の ID。`service_name` は TAG、`span_attributes.scenario` などは展開された Field です。イベントとリンクは JSON で保持します。 | 独立した Mito 追記専用テーブル。`trace_id` はパーティション列とスキップインデックスの対象列を兼ねますが、**主キーの TAG ではありません**。 |
| メトリクス `demo_checkout_requests_total` | ある時系列の 1 時点のサンプル | ミリ秒精度の時間インデックス、数値列。`service`、`scenario`、`result`、`instance_id` などが TAG です。 | Metric Engine の論理テーブル。複数のメトリクスのサンプルは `public.greptime_physical_table` を共有し、各行に所属する論理テーブルを示す情報を持ちます。 |

### イベントのワイドテーブル：必要な情報を列にし、属性をすべて展開するわけではない

ログでは、よく使う項目をそのままフィルターや JOIN に使えるフィールドにし、利用頻度の低い属性は JSON に残します。必要に応じて `x-greptime-log-extract-keys` で属性を列として抽出します。一方、Trace V1 は属性をプレフィックス付きの型付き列に展開し、出現しない属性は NULL とします。ルールに従って列を追加できますが、あらゆる型の衝突を自動変換できるわけではありません。`append_mode=true` はイベントを保持するための選択で、同じサービスの同時刻の 2 件のレコードを 1 件の更新として扱いません。このプロジェクトでは Trace V2 の JSON2 属性モデルは使っていません。

ソースコード：[ログの固定列](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/logs.rs#L211-L359) · [属性の抽出](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/logs.rs#L559-L675) · [Trace V1 の属性展開](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/servers/src/otlp/trace/v1.rs#L426-L468) · [トレースのパーティションとインデックス](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/operator/src/insert.rs#L1283-L1327)

### メトリクスの物理ワイドテーブル：メトリクスごとにファイルを作らず、Region のレイアウトを共有

**メトリクスのマッピングの概略**

``` text
public.demo_checkout_requests_total  #1571 ─┐
同じ DB のほかの論理メトリクステーブル      ├→ public.greptime_physical_table #1418
                                             ├─ Mito データグループ 0：時刻、値、共有 TAG、内部キー
                                             └─ Mito メタデータグループ 1：論理 Region / 列のマッピング（ts / k / v）

書き込まれる行の概念表現：(__table_id=1571, __tsid, TAG..., timestamp, value)
論理テーブルの読み取り：投影先を物理列に書き換え、__table_id = 1571 を追加
```

1.  **列の共有：**異なるメトリクスにある同名のラベルは、同じ物理列を使います。新しいラベルがあれば共有 Region に NULL 許容の物理列を追加し、論理テーブル固有の列マッピングも登録できます。各テーブルから見える列は引き続き独立しています。SQL のテーブル名を置き換えるわけでも、欠けているラベルをゼロで埋めるわけでもありません。
2.  **ストレージキー：**`__table_id` はメトリクスの所属先を示します。`__tsid` は NULL でないラベルの名前と値から生成される時系列のハッシュで、時刻やサンプル値とは別です。物理キーのプレフィックスは `(__table_id, __tsid)` で、元のラベル情報も保持します。既定の sparse パスでは内部キーと実際のラベルをバイナリ形式の主キーにエンコードできます。この 2 列はエンジン内部の構造であり、`SHOW CREATE TABLE` に表示されることを前提にしてはいけません。
3.  **読み書き時の変換：**論理 Region ID から論理テーブル ID を取得し、書き込みリクエストをデータ Region へ送ります。スキャンでは列の投影を書き換え、利用者の指定条件を保持したまま論理テーブル ID の述語を追加します。物理テーブルを直接クエリしても、この論理テーブルのフィルターは自動では追加されません。分離はリクエストが対象とするテーブルの範囲と権限によるもので、物理リソースが分離されるわけではありません。

**デモでの実測：**論理メトリクステーブルは `public` に 109、`ops` に 525、`rustfs` に 749 あり、各データベースに 1 つの物理メトリクステーブルがあります。計 1,383 の論理テーブルを 3 つの物理テーブルが支えています。`public` にある例の論理テーブルの DDL に表示されるのは 12 列、物理テーブルの DDL に表示されるのは 39 列です。これらの数字は共有の実態を示すもので、圧縮率、Region の総数、時系列数ではありません。カタログは書き込みに伴って変化するため、先の [データ点検レポート](greptimedb-data-report.ja.md) は別の時点のスナップショットを記録しています。

ソースコード：[オプションと Region のグループ分け](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/store-api/src/metric_engine_consts.rs#L19-L70) · [物理主キー](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/create.rs#L521-L592) · [TSID の算出アルゴリズム](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/row_modifier.rs#L181-L249) · [読み取り計画の書き換え](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/read.rs#L140-L240) · [列の追加とマッピングの更新](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/engine/alter.rs#L114-L216) · [Region メタデータの書き込み](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/metric-engine/src/metadata_region.rs#L633-L666)

## 03. Mito：WAL とメモリから、読み取り範囲を絞れる列指向ファイルまで

Region は読み書きと復旧を行うシャードの単位です。現在の Memtable、凍結済みの Memtable、読み取りに使用できる SST のバージョン、書き込みの進捗位置を管理します。Metric Engine のデータグループもメタデータグループも最終的に Mito が扱います。ログとトレースは Mito を直接使用します。

1.  **オンライン書き込み：**Frontend はパーティション式に従って行をグループ化し、現在のリーダーを調べて Datanode に送ります。Mito のワーカーは変更操作（mutation）に行のシーケンス番号を割り当て、LogStore 経由で WAL に一括追記してから、Memtable とコミット済み位置を更新します。通常は 1 件ごとに S3 に書き込むわけではありません。WAL を同期するか、省略するかはプロバイダーと設定によって決まります。デモでは `raft_engine` と `sync_write=true` を設定し、専用のローカル WAL 用 PVC を使用します。
2.  **フラッシュ結果の反映：**現在の Memtable を凍結し、新しい書き込みを新しい Memtable に振り向けます。バックグラウンドで凍結済みデータを L0 の Parquet SST として書き出し、ファイルのメタ情報を生成したうえで、`RegionEdit` で追加ファイルと `flushed_entry_id` / `flushed_sequence` を反映します。Manifest の永続化後にメモリ上のバージョンを切り替え、古い WAL を回収可能としてマークします。WAL への追記は SST のアップロード完了を意味せず、回収可能になってもファイルがすぐ削除されるわけではありません。
3.  **コンパクション：**通常は時間範囲ごとに候補 SST を選び、イミュータブルな列指向ファイルを書き直します。同じ Manifest の更新で新ファイルを追加し、旧ファイルを除外します。これにより、読み取り時にマージが必要な重複範囲を持つファイルが減ります。実際の選択、重複排除・マージ、ファイル回収はモード、TTL、読み取りバージョンに左右されます。コンパクションでフラッシュや WAL の進捗位置が進むことはありません。
4.  **復旧：**Region を開くときは Manifest のチェックポイントとそれ以降のバージョン差分を読み、SST の集合と永続化済み位置を再構築します。通常の復旧では続けて `max(replay_checkpoint, flushed_entry_id) + 1` から WAL をリプレイします。行の sequence と WAL のエントリ ID はそれぞれ別の進捗を示し、Metasrv のルーティングバージョンとも異なります。

ソースコード：[WAL の後に Memtable へ書き込み](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/worker/handle_write.rs#L105-L149) · [フラッシュによる変更のコミット](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/flush.rs#L514-L545) · [バージョンの反映と回収](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/worker/handle_flush.rs#L442-L482) · [コンパクションによる変更](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/compaction/compactor.rs#L819-L845) · [復旧位置とリプレイ](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/region/opener.rs#L925-L1007) · デモ：[WAL の設定](deploy/greptime/config/datanode.toml)

### ファイルの構造とスキャン対象の絞り込みは相互に補完する

SST の Parquet 列指向レイアウトにより、スキャン時は必要なフィールドだけを投影できます。ソースコードにあるフラット形式を例にとると、利用者のデータに加えて、バイナリエンコードされた主キー、sequence、op type を格納します。これらの内部列を使い、読み取り時に複数バッチの書き込みを正しくマージし、削除を処理し、テーブルモードに応じて重複を排除します。インデックス付きの SST は、全文・Bloom・転置インデックスなどを別の Puffin ファイルに格納できます。Parquet の行グループ統計やインデックスを使い、条件に合わないことが分かるデータをスキップできます。読み取りでは未フラッシュの Memtable も考慮する必要があり、オブジェクトストレージのファイルだけを見ればよいわけではありません。

ソースコード：[Parquet の内部列の例](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/parquet/flat_format.rs#L1438-L1456) · [Parquet / Puffin の配置](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/location.rs#L47-L66) · [Memtable と候補 SST の組み立て](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/read/scan_region.rs#L510-L599) · [行グループのプルーニング](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/sst/parquet/reader.rs#L878-L965)

**RustFS のオブジェクトパス構造の概略**

``` text
greptime/data/greptime/public/
├─ 1026/1026_0000000000/       # demo_traces の Region 0
│  ├─ <SST>.parquet
│  ├─ index/<SST>.puffin
│  └─ manifest/<20 桁のバージョン>.json
└─ 1418/1418_0000000000/       # メトリクスの共有物理テーブル
   ├─ data/                  # データグループ、SST / index / manifest
   └─ metadata/              # 論理 Region / 列のマッピンググループ、SST / manifest
```

このツリーはデモの RustFS オブジェクト一覧をもとに簡略化したもので、ファイル ID は省略しています。元の一覧は検証用ワークスペースに保管し、ソースコードには同梱していません。一覧には `.checkpoint` と `_last_checkpoint` もありましたが、すべての Region に常にチェックポイントやインデックスがあるわけではありません。この一覧は PVC の実使用量も性能ベンチマークも示しません。過去の WAL 実験は同じ Datanode を元の PVC で復旧したもので、ディスクを失った場合の復旧を実証してはいません。

## 04. 3 種類のメタデータを区別する：etcd、Metric メタデータ Region、Mito Manifest

| 格納先 | 分かること | 担当しないこと |
|----|----|----|
| etcd / Metasrv | この名前に対応する Table ID は何か。どのような列があるか。物理 Region はどのノードにあるか。 | 観測データの行は保存せず、SST や WAL の管理台帳でもありません。 |
| Metric メタデータ Region | この共有物理 Region グループにどの論理 Region が属しているか。論理列はどのようにマッピングされるか。 | ノード間のリーダー選出やルーティングは担わず、etcd のテーブル定義にも取って代わりません。 |
| Mito Manifest | この Region の現在のバージョンにはどの SST があるか。WAL のどの位置までフラッシュ済みか。 | 全体のテーブル名カタログは保存せず、Region のリーダーも決定しません。 |

### etcd の KV：名前から ID を引き、ID から定義とルートを引く

このデモの `storeKeyPrefix=greptime-allinone-demo` は、Chroot KV バックエンドがバイト列としてキーの先頭に直接連結します。**スラッシュは自動挿入されません。**論理キーは複数の区切りからなる UTF-8 文字列で、数値 ID は 10 進表記です。下表に挙げた主な値は構造化された JSON ですが、etcd のすべての値が同じエンコーディングとは限りません。

| 論理キー（プロジェクトのプレフィックスを付ける前） | 値の構造 | 用途 |
|----|----|----|
| `__table_name/{catalog}/{schema}/{table}` | `TableNameValue { table_id }` | 論理名から Table ID を特定します。データベースごとのプレフィックスで名前を列挙することもできます。 |
| `__table_info/{table_id}` | `TableInfoValue { table_info, version }`。`table_info.meta` はスキーマ、エンジン、キー、オプションを含みます。 | DDL、列の型、テーブルの動作を定義します。`version` は etcd の revision とは別です。 |
| `__table_route/{table_id}` | `type` を持つ列挙型。`physical` は `region_routes` やバージョンなどを保持し、`logical` は `physical_table_id` のみを参照します。 | Region のパーティションとリーダー／フォロワーを管理します。物理ルートが変わっても、それを参照する論理ルートを一つずつ書き換える必要はありません。 |
| `__dn_table/{node_id}/{table_id}` | `DatanodeTableValue`：リーダー／フォロワーの RegionNumber の一覧と、フラットな `engine`、`region_storage_path`、Region / WAL オプションなど。 | Datanode が起動時にノードのプレフィックスで担当 Region を列挙し、開くために使います。 |

**ローカルの etcd の値から主要フィールドを抜粋**

``` text
greptime-allinone-demo__table_name/greptime/public/demo_checkout_requests_total
    → {"table_id":1571}
greptime-allinone-demo__table_route/1571
    → {"type":"logical","physical_table_id":1418}
greptime-allinone-demo__table_route/1418
    → {"type":"physical","region_routes":[…]}       # 今回は 1 つ。リーダーはノード 2

greptime-allinone-demo__table_name/greptime/public/demo_traces
    → {"table_id":1026}
greptime-allinone-demo__table_route/1026
    → {"type":"physical","region_routes":[…]}       # 16 個。リーダーはノード 1 / 2 に各 8 個
__dn_table/1/1026 / __dn_table/2/1026（この行ではデプロイのプレフィックスを省略）
    → ノード 1 は偶数の RegionNumber、ノード 2 は奇数の RegionNumber を持つ。フォロワーの一覧はいずれも空
```

`RegionId = (table_id << 32) | region_number`。下位 32 ビットのうち、上位 8 ビットが group、下位 24 ビットが sequence です。例えば Table ID 1026 と RegionNumber 12 を組み合わせると `4406636445708` になり、後述のクエリ計画にもこの値が現れます。SQL のシステムビューは元のメタデータを投影したものです。論理テーブルのクエリで Region ID が表示されても、etcd にそのテーブル専用の物理ルートが別にあるとは限りません。

**メタデータの更新方法：**物理テーブルを作成する場合、テーブル名をロックして存在を確認し、名前のマッピング、テーブル定義、ルート、ノードインデックスなどの変更を一つのトランザクションにまとめます。テーブル定義と物理ルートを更新するとき、CAS は JSON の `version` だけでなく、読み取った旧値の生バイト列を比較します。ノードインデックスに対して別途 CAS を行う必要はありません。この KV トランザクションはコントロールプレーンのメタデータを保護するものであり、複数の Region にまたがるデータ書き込みのトランザクションとは別です。

ソースコード：[プレフィックスを付けるラッパー](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/kv_backend/chroot.rs#L155-L246) · [TableInfoValue](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_info.rs#L83-L114) · [ルートの列挙型](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_route.rs#L41-L113) · [ノードインデックス](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/datanode_table.rs#L39-L143) · [RegionId のエンコード](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/store-api/src/storage/descriptors.rs#L29-L94) · [テーブル作成時の複合トランザクション](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key.rs#L828-L907) · [旧値との比較](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/common/meta/src/key/table_info.rs#L151-L192) · [Manifest のフィールド](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/mito2/src/manifest/action.rs#L132-L169)

## 05. 横断分析：実行フレームワークは共有し、データの業務上の意味は区別する

このバージョンでは、SQL と PromQL は異なるクエリの入口です。PromQL では `PromPlanner` が DataFusion の論理計画を組み立てます。SQL は論理メトリクステーブルを直接スキャンすることも、CTE 内で `TQL EVAL` を使って PromQL の結果セットを得ることもできます。分散プランナーはプッシュダウンできる部分計画に対して `MergeScan` を生成し、パーティション条件で Region を選んで Datanode に部分計画を送ります。既定のハンドラーは Region のリーダーから読み取ります。すべての JOIN、集約、式が Datanode にプッシュダウンされるとは限りませんが、データを別のデータベースへエクスポートしなくても関連付けられます。

ソースコード：[PromQL の論理計画の入口](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/planner.rs#L324-L359) · [MergeScan の構築とフォールバック](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/dist_plan/planner.rs#L174-L235) · [パーティション述語によるプルーニング](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/query/src/dist_plan/planner.rs#L279-L376) · [Substrait / Arrow Flight](https://github.com/GreptimeTeam/greptimedb/blob/v1.3.2/src/client/src/region.rs#L75-L116) · [TQL CTE のドキュメント](https://docs.greptime.cn/user-guide/query-data/cte)

### 手順 A：傾向から詳細へ、3 つのキーで関連付ける

[このプロジェクトの 3 シグナルを関連付ける SQL](sql/02_three_signals.sql) は TQL に依存しません。シナリオ、結果、インスタンスごとに累積カウンターの期間開始前の基準値を取得し、`LAG` で増分を計算します。値が減った場合はリセットとして扱い、基準値がない場合は最初のサンプルの増分を NULL とします。その後、メトリクスの差分、注文処理を統括するスパン、ゲートウェイの最終結果ログをそれぞれ集約し、**UTC の 30 秒単位の時間枠 + サービス + シナリオ** で JOIN します。メトリクスはエクスポート時刻、スパンとログはイベント時刻に基づいて時間枠へ割り振ります。キー集合の和集合を使って一部のシグナルが欠ける組み合わせも残し、3 種類の元の行を直接 JOIN した場合に生じる、行数の掛け算による膨張を避けます。

### 手順 B：リクエストとスパンを厳密に照合する

[時間枠からトレース ID を探し](sql/03_bucket_traces.sql)、[厳密に照合する SQL](sql/01_trace_logs.sql) で、まず `trace_id` と終了時刻を含まない半開区間で候補を絞り、`trace_id + span_id` で業務ログを左外部結合します。トレース ID だけでは、同じリクエスト内でも関係のないログが各スパンに結び付きます。正常なリクエストの例では、UTC 10:40–10:45 の時間範囲で 10 件のスパンが返り、`checkout.completed` と `payment.attempt.completed` の 2 件のイベントが一致します。業務ログのないスパンも表示されます。

**再検証できるプルーニング：**同じ時間範囲でも、時刻だけで絞ると計画にはトレースの Region が 16 個並びます。例の `trace_id` を追加すると、`MergeScanExec` に表示されるのは Region `(1026, 12)` だけです。これはパーティションプルーニングの証拠ですが、インデックスが使われたことや、レイテンシーが 16 分の 1 になったことを示すものではありません。Region 内では別途、SST、行グループ、インデックスによる絞り込みと、最終的な述語の評価が行われます。

今回、SQL の CTE 内で `TQL EVAL` がメトリクスの行を返すことも確認しました。これは任意で使える混合クエリ機能であり、既存のデモで 3 シグナルを扱う SQL の実装には使っていません。時間枠をそろえても、個々のメトリクスサンプルが特定のリクエストと 1 対 1 で対応するわけではなく、因果関係の証拠にもなりません。シグナルを関連付けるキーはアプリケーション、Collector、正規化ルールで用意するもので、データベースが文脈を自動で補うことはありません。

## 06. 効率化の仕組みと、確認が必要な最適化の効果

| 仕組み | 削減できるもの | 代償と検証方法 |
|----|----|----|
| メトリクスのデータ領域と列の共有 | 多数の小規模なメトリクステーブルが個別に管理する物理 Region、Memtable、ファイルを減らします。同名のラベルは同じ列に格納できます。 | 論理カタログのエントリは残り、ラベルのカーディナリティーが引き続き時系列数を決めます。共有パーティションは複数のメトリクスの読み書きを担います。列の増加、アクティブな時系列、書き込みが集中する Region を監視します。 |
| WAL のバッチ書き込み + フラッシュ / コンパクション | 細かな書き込みをバッチにまとめ、イミュータブルな列指向オブジェクトにすることで、イベントごとにリモートへ直接書き込む負荷を抑えます。 | メモリへの負荷、バックグラウンドでのマージ、オブジェクトアクセスのコストがかかります。WAL のレイテンシー、フラッシュとコンパクションのリソース使用量や処理待ちを計測し、オブジェクト数をスループットとみなさないようにします。 |
| パーティション、投影、インデックス | パーティションはリモートのアクセス先を、投影は読み取る列を、時間条件やインデックスは候補のファイルや行グループを減らします。 | トレース ID でのパーティショニングは ID を指定した検索に適していますが、時刻のみの検索や全体を俯瞰するクエリでは複数の Region をスキャンすることがあります。インデックスは書き込み、格納、マージのコストを増やします。まず `EXPLAIN` を確認し、次にスキャンしたバイト数やレイテンシーの実測値などで評価します。 |
| 共通の SQL による横断分析 | 複数のバックエンド間での手作業による整合、データのコピー、重複したモデリングを減らします。 | 広い時間範囲、多数の JOIN、高カーディナリティーのクエリは書き込みとリソースを取り合います。先に列、時刻、サービスを絞ってから集約や照合を行い、保持ポリシーとクエリ予算はシグナルごとに分けます。 |

**このデモの限界：**2 つの Datanode は同一ホスト上にシャードを分散する構成であり、2 レプリカではありません。Metasrv と etcd はそれぞれ単一レプリカです。Region の自動フェイルオーバーは無効で、WAL はローカルボリュームにあります。外部からの監視プローブ、具体的な TTL、容量、障害復旧の保証は別途評価が必要です。本稿では負荷ベンチマークやコストの比較実験を行っておらず、本番環境のスループットや RPO/RTO は推定していません。

## 07. 現在のデモで再検証する手順

リポジトリのルートで `python3 -B scripts/port-forward-consoles.py` を実行し、ローカルのポート転送を開始します（デモの概要は [README](README.ja.md) を参照）。スクリプトが出力する GreptimeDB Dashboard の実際のポートを使い、`public` を選びます。別のローカルインスタンスへの誤接続を避けるため、まずバージョンが `1.3.2` であることを確認します。etcdkeeper はこのデモの etcd にのみ接続します。このページにある完全なキー名を選んで JSON を開けます。閲覧するだけなので書き込み権限は不要です。

### SQL：バージョン、論理テーブルのマッピング、トレースのルーティング

``` sql
SELECT version();
SHOW CREATE TABLE demo_checkout_requests_total;
SHOW CREATE TABLE greptime_physical_table;
SELECT peer_id, is_leader, COUNT(*) AS regions
FROM information_schema.region_peers
WHERE table_schema = 'public' AND table_name = 'demo_traces'
GROUP BY peer_id, is_leader ORDER BY peer_id;
```

### SQL：Region のプルーニングの比較と 2 キーでの関連付け

``` sql
EXPLAIN SELECT timestamp, service_name, span_id FROM demo_traces
WHERE timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND timestamp < CAST(1797158700 AS TIMESTAMPSECOND);

EXPLAIN SELECT timestamp, service_name, span_id FROM demo_traces
WHERE timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND timestamp < CAST(1797158700 AS TIMESTAMPSECOND)
  AND trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284';

SELECT s.timestamp, s.service_name, s.span_name, l.body AS event
FROM demo_traces s LEFT JOIN demo_logs l
  ON s.trace_id = l.trace_id AND s.span_id = l.span_id
  AND l.trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284'
  AND l.timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND l.timestamp < CAST(1797158700 AS TIMESTAMPSECOND)
WHERE s.trace_id = 'cffb5abd9c2a4fb59ea2492f7ec69284'
  AND s.timestamp >= CAST(1797158400 AS TIMESTAMPSECOND)
  AND s.timestamp < CAST(1797158700 AS TIMESTAMPSECOND)
ORDER BY s.timestamp, s.span_id;
```

### SQL：CTE 内の TQL（独立した例）

``` sql
WITH req AS (
  TQL EVAL (1797158400, 1797158700, '30s')
  sum by (scenario)(rate(demo_checkout_requests_total{service="gateway-service"}[5m]))
  AS req_per_sec
)
SELECT * FROM req LIMIT 3;
```

例のトレース ID は、このデモの過去のトラフィックから取得したものです。新規デプロイでは、注文レスポンスの `X-Trace-Id` と、それに対応する UTC の時間範囲に置き換えてください。テーブル ID、Region の配置、カタログ内の件数はいずれも再構築で変わる可能性があります。データの集計結果は [前回のデータ点検レポート](greptimedb-data-report.ja.md)、ソースコードの参照先は [GreptimeDB v1.3.2 の固定タグ](https://github.com/GreptimeTeam/greptimedb/tree/v1.3.2) と [リリースノート](https://docs.greptime.com/release-notes/release-1-3-2) を参照してください。今回の検証では、デプロイ構成の変更、業務データの書き込み、強制フラッシュはいずれも行っていません。
