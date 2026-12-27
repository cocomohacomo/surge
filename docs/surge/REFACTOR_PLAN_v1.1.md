# SURGE v1.1.1 リファクタ計画書

- Document: REFACTOR_PLAN_v1.1.md
- Target specification: `docs/surge/SPECIFICATION_v1.1.md` (Version 1.1.1)
- Status: Implementation plan
- Scope: Core Admission / Cognitive Bias / ContextGraph / Journal / QIF / compatibility / conformance
- Planning baseline: v1.1.1 specification and the implementation-divergence audit
- Rule: This document is a plan, not evidence that any listed work is already implemented.

## 1. Purpose

本書は、SURGEの現行実装をv1.1.1の規範アーキテクチャへ移行するための実装計画、依存関係、完了条件、検証方法を定義する。

目標とする標準経路は次のとおり。

```text
Input Adapter
    |
    v
Minimal Projection Envelope
    |
    v
Admission Gateway
    |-- envelope / idempotency validation
    |-- inventory revision / target validation
    |
    v
Core Graph Observation
    |
    v
Internal Signal Builder
    |
    v
Cognitive Bias Engine
    |
    v
Immutable Cognitive Decision Record
    |
    v
Atomic Core Admission Coordinator
    |-- Information
    |-- Projection provenance
    |-- Cognitive decision trace
    |-- Cluster / Membership
    |
    v
Event Journal (single commit boundary)
    |
    v
ContextGraph replay / published state
```

External ProjectorはInformation、最近傍候補Cluster、distance/score、Metric Profile、Inventory Revisionを提示する。分類、Membership Weight、Graph変更の最終決定はSURGE Coreが所有する。

## 2. Design invariants

実装中および移行後も、以下を破ってはならない。

1. ProjectorはSURGEのCognitive ClassificationやMembership Weightを決定しない。
2. Coreはモデル推論や外部Semantic LabelをAdmissionの必須条件にしない。
3. Minimal Projectionの意味フィールドはInformation、Target Cluster、Distanceの3つとする。
4. TargetがnullならDistanceもnull。Targetが存在する場合は有限値Distanceを要求する。数値0を欠損値として扱わない。
5. Metricの方向・尺度・バージョンが異なる値を無条件に比較しない。
6. 未知の内部SignalはUNKNOWNとして保持し、0や正の証拠へ暗黙変換しない。
7. Cognitive Decisionは特定のGraph State VersionとPolicy Versionに対して一度だけ確定し、Replay時に再計算しない。
8. Information、Projection Provenance、Decision Trace、Membershipは同じAtomic Journal Transactionに含める。
9. Journal Commit前に公開Graph Stateを変更しない。
10. No-target InformationもProvisional Singletonまたは明示設定されたHolding ChaosClusterへ永続的に所属させる。
11. Cognitive Bias ClassificationをDOG / PERSON等のSemantic TaxonomyやCluster Partitionとして扱わない。
12. Question / Interest / Focusは注意制御であり、真偽・重要性・履歴消去の判断ではない。
13. Legacy APIと新標準APIを明確に分離し、互換性のための旧経路を新規標準経路へ逆流させない。
14. Core Integrity GateとProjector Semantic Quality Gateは独立させ、いずれかがFAILまたはNOT_RUNならAggregate Gateを通過させない。

## 3. Work packages and order

### Phase 0: Baseline and failure stabilization

**目的:** リファクタの前提となる実装・CI状態を固定し、既存障害を新規変更と混同しない。

作業:
- 対象Branch、HEAD SHA、仕様Version、Schema Version、テスト一覧を記録する。
- 既存CIの失敗を分類し、再現可能なBaselineとして保存する。
- 浮動小数点の完全一致比較を許容誤差比較へ変更する。ただし許容誤差はテストの意図に基づいて明示する。
- Cognitive Biasの期待値とFocus/Association寄与の仕様不整合を解消する。
- Schema Fixtureの必須フィールド不足など、既知のテスト失敗を修正する。
- 以降の変更でBaselineの失敗が増えていないことを確認する。

完了条件:
- Baseline CI結果と失敗分類が文書化されている。
- 既知失敗は修正済み、またはIssue化されて責任範囲が明確。
- 以降のPhaseで比較可能なテスト基準が存在する。

### Phase 1: Minimal Projection Contract normalization

**目的:** C++、Python、JSON Schema、Fixture、CLIの境界契約を一つにする。

作業:
- Semantic Payloadを `information`、`target_cluster`、`distance` に統一する。
- Operational EnvelopeをSemantic Payloadから分離する。
- Target / DistanceのOptional表現をC++で明示し、`has_target_cluster` とdouble値の組合せによる曖昧さを除く。
- Python AdapterとJSON Schemaに同じnull整合性・数値制約を実装する。
- `schema_version`、packet_id、idempotency_key、source identity、observed_at、projector_profile、inventory_revisionをEnvelopeとして定義する。
- Metric Profileにmetric_id、metric_version、direction、scale、normalization_id、projector_id、projector_versionを保持する。
- Metric Profileの責任主体をProjector Envelopeへ統一し、Core内部Signal Snapshotへ誤って混在させない。
- Inventory RevisionをAdmission時に照合する。
- UNKNOWN Signalのデフォルトをknown扱いにせず、未観測を明示する。
- 旧Schemaの読み取り互換性と新Schemaの書き込み要件を分ける。

必須テスト:
- Targetあり / Distanceあり。
- Target null / Distance null。
- Target null / Distance 0、Targetあり / Distance nullの拒否。
- NaN、Infinity、範囲外値、方向不正、Metric Profile欠落の拒否。
- 異なるMetric Profileの値を比較しない。
- Stale Inventory RevisionとUnknown Targetの拒否。
- C++ / Python / JSON Schemaで同一Fixtureの受理・拒否が一致する。
- 同じidempotency keyで同一内容は再送許可、異なる内容はConflict。

完了条件:
- Canonical SchemaとFixtureが一意に定義される。
- 全Adapterが同じ契約に適合する。
- Schema ValidationだけでなくRuntime Validationも一致する。

### Phase 2: Core-owned Graph Observation and Signal Builder

**目的:** 外部が渡した認知信号を使う状態から、CoreがContextGraphを観測して内部Signalを導出する状態へ移行する。

作業:
- Graph ObservationにState Version、Graph Digest、Completeness、対象範囲、Processed / Deferredを含める。
- Observationが不完全な場合はDecisionを実行しないか、明示的なUNKNOWNとして扱う。
- GraphからAssociation、Focus Alignment、Interest Activation、Question Pressure、Novelty、Recurrenceの入力特徴を導出するInternal Signal Builderを実装する。
- 取得不能・予算不足・未定義・対象なしを区別し、SignalごとにKnown / Unknown状態を保持する。
- Signal Builderは同じGraph State Version、Focus、Policy設定に対して決定論的に同じ結果を返す。
- 外部Providerはテスト用・拡張用に限定し、Production Admissionの必須依存にしない。
- Graph Observation中のCluster InventoryとProjectionが参照したInventory Revisionの整合性を検証する。

必須テスト:
- 完全Observationと不完全Observationの差異。
- 欠損SignalがUNKNOWNとして伝播する。
- Budget exhaustionでLogical Focusが縮小しない。
- 同一Graph State VersionからのSignal再現性。
- Graph State Version不一致時のDecision拒否。
- 外部ProviderなしでCoreがSignalを構築できる。

完了条件:
- Production経路がGraph Observationから内部Signalを生成する。
- Signalの由来・既知性・観測範囲が追跡可能。
- 不完全Observationを完全状態と誤認しない。

### Phase 3: Cognitive Decision and immutable trace

**目的:** Cognitive Biasを単独Evaluatorから、Coreの永続化可能な意思決定記録へ引き上げる。

作業:
- Policy ID / Version / Digestを固定したDecision Recordを定義する。
- Input Projection、Graph State Version、Graph Digest、Signal Snapshot、Signal Coverage、Metric Profile、正規化Association Affinity、各Bias Contribution、Classification、Membership Weightを記録する。
- Classificationは認知的な注意・組織化の軸であり、Semantic TypeやTruth Confidenceと分離する。
- Membership WeightはCore内部でのみ計算する。
- No-target時はAssociationを無理に算出せず、Novelty / Unresolved等の既知SignalとUNKNOWNを区別して評価する。
- 全Signal Unknownや評価不能の場合の明示的なUnresolved / deferred policyを定義し、暗黙のゼロ埋めを禁止する。
- Decision Record Codec、Canonical Serialization、Digestを実装する。
- Replay時はDecision Recordを復元し、Policyを再実行しない。
- Policy Version変更は過去Decisionの書換えではなく、新規Decisionとして扱う。

必須テスト:
- 同一入力・同一Graph Version・同一Policy VersionでDecision Digest一致。
- Signal UNKNOWNの寄与処理。
- No-targetとTargetありの分岐。
- 全寄与ゼロ、部分欠損、境界値、NaN / Infinityの拒否。
- Policy Version違いがDecision Digestに反映される。
- Serialize / Deserialize往復一致。
- ReplayがEvaluatorを呼ばず同一Decisionを復元する。

完了条件:
- Admissionで確定したDecisionが不変のJournal Eventとして表現できる。
- Decisionの完全な監査情報と再現性がある。
- Graphへ書き込むMembership Weightの唯一の正本がDecision Recordである。

### Phase 4: ContextGraph model alignment

**目的:** ContextGraphをCore-owned cognitive membershipの正規モデルに整える。

作業:
- Graph NodeにInformationを追加する。
- InformationのImmutable Content / Reference / Digest / Source Provenanceを定義する。
- Provisional ClusterのLifecycle Stateと作成理由を追加する。
- No-target Admission時にProvisional Singletonを作成し、InformationとのMembershipを同時に生成する。
- ChaosClusterを利用する場合はContext Scopeを持たせ、グローバル unresolved rootへの無条件集約を避ける。
- Membership Weightの意味と所有者をCore Decision Recordへ変更する。
- GraphRelationのContainsコメント・API・Serialization・Testsから「upstream classifier weight」前提を除く。
- Cognitive Bias ClassificationをSemantic Clusterのclassification / partition keyとして使用しない。
- 必要ならCognitive BiasをMembership属性またはDecision Trace参照として保存する。
- Cluster Merge / Split / Reparentは明示的なLifecycle Operationとして分離し、Lineageを保持する。
- 既存Journal Recordの読取互換性を維持し、過去イベントを破壊的に書き換えない。

必須テスト:
- Information NodeとMembershipの一意性。
- Provisional Singletonの作成・再起動・Replay。
- Context-scoped ChaosClusterへの所属。
- Core Decision WeightとGraph Membership Weightの一致。
- Semantic Partitionの誤生成がない。
- Merge / SplitのLineage保持。
- 同一Informationの重複Node生成防止。

完了条件:
- Graph構造がv1.1.1の最小Admissionを直接表現できる。
- Membership Weightを外部Projectorが決定できない。
- 旧Graph Eventを読み取れる。

### Phase 5: Atomic Core Admission Coordinator

**目的:** Minimal ProjectionからJournal Commit、Graph公開までを一つのCore所有トランザクションにする。

作業:
- CoreAdmissionCoordinatorを実装し、Admission Gateway、Observation、Signal Builder、Cognitive Bias、Decision Codec、ContextGraph Event Preparation、EventJournalを統合する。
- Packet Identity、Idempotency、Information、Projection Provenance、Decision Trace、Cluster、Membershipを一つのTransaction Batchに含める。
- GraphのPrepare段階で全ID・参照・Revision・Lifecycle・容量を検証する。
- Journal Commit成功前に公開Graph Stateを変更しない。
- Commit後のGraph Replayを冪等にする。
- Commit前失敗、Commit後Replay前終了、Replay中断、再起動、同一Packet再送を検証する。
- Journal Commit済みDecisionは再計算せずReplayする。
- Typed Failure Codeを整備する。少なくとも INVALID_ENVELOPE、UNKNOWN_TARGET、STALE_INVENTORY、IDEMPOTENCY_CONFLICT、RESOURCE_EXHAUSTED、OBSERVATION_INCOMPLETE、DECISION_FAILURE、JOURNAL_FAILURE、REPLAY_FAILUREを扱う。
- State Version、Journal Watermark、Graph Digest、Packet Index、Idempotency Indexの整合性を監査する。
- C APIとPython APIから同じCoordinatorへ到達するよう配線する。

必須テスト:
- 1トランザクションでInformation / Decision / Membershipが全て確定。
- Journal Commit前の各障害注入でGraph / Version / Indexが不変。
- Commit後Replay前のプロセス終了から完全復旧。
- Replay途中失敗から再実行してDigest一致。
- 同一Packet複数回送信で二重登録しない。
- 同じKeyの異なるPayloadは拒否。
- Stale RevisionはGraphを変更しない。
- Concurrent AdmissionのRevision競合を検出。
- Snapshot + Journal TailとFull ReplayのDigest一致。

完了条件:
- Core Admissionが唯一の標準Write Pathとなる。
- Atomicity、Idempotency、ReplayのE2E Gateを通過する。
- C / C++ / Pythonの各入口が同じ永続化意味論を持つ。

### Phase 6: Question / Interest / Focus Core integration

**目的:** QIFの外部選択値受け渡しを縮小し、Graph状態からCoreが導出・管理する。

作業:
- Question Identity、Lifecycle、Provenance、Resolution BasisをCore所有にする。
- InterestをCluster / Question / bounded ContextへのAllocationとしてCore内で評価する。
- Interestの各要因にScale、Source、Evaluation Version、Known / Unknownを保持する。
- FocusをLogical Graph Scopeとして定義し、空間座標や3D Bounding Boxに依存させない。
- Question Pressure、Interest Activation、Focus AlignmentをGraph ObservationからSignal Builderへ供給する。
- Focus Hysteresis / Dwellを導入する場合は明示的なPolicyとJournal Eventで管理する。
- Logical Focus、Processed、Deferred、Budgetを別々に表現する。
- 旧QIF Controllerは互換Adapterへ移動し、Core Admissionの必須外部入力から除外する。
- QIF変更がMembershipやTruthを直接変更しないことを保証する。

必須テスト:
- Question LifecycleとResolution Basis。
- InterestのUNKNOWN伝播。
- Focus変更とMembership不変性。
- Budget超過時のDeferred保持。
- Focus Hysteresisの決定論的Replay。
- 外部Question / Interest / Focus IDの偽装・不整合を拒否。
- QIFを利用しないMinimal Admissionも成立する。

完了条件:
- QIFがCore管理状態としてGraph / Journalと整合する。
- FocusはAttention Boundaryとしてのみ作用する。
- QIFがAdmissionの意味的必須条件にならない。

### Phase 7: Legacy isolation and public API migration

**目的:** Projector主導の旧方式を隔離し、互換性を壊さず新方式を標準化する。

作業:
- Legacy Structured Projection APIを明示的なLegacy Namespace / Adapterへ分離する。
- 旧Projectorが渡すClassification / Membership Weightを新Core Admissionが採用しないことを保証する。
- 旧E2E（例: Projector Double Core経路）をLegacy Compatibility Testとして位置づけ直す。
- 新しいMinimal Projection E2Eを標準Conformance Testにする。
- Shadow Modeで旧経路と新経路のAdmission結果・Retention・Replay・Resourceを比較する。
- 意味分類の一致をCoreの正しさと誤認しない。Projector品質は独立Gold Corpusで評価する。
- README、Implementation Map、API Docs、Examples、CLIを更新し、Normative / Implemented / Legacy / Deferredを明記する。
- C API、Python Adapter、CLIの公開入口をCore Admission Coordinatorへ接続する。
- 旧Journal Readerと既存Recordの読み取りを維持する。

必須テスト:
- Legacy入力をMinimal Contractへ安全に変換。
- Legacy Weight / ClassificationがCore Decisionを上書きできない。
- 旧Record Replay。
- 新規Admissionが旧Projector経路を経由しない。
- Shadow Modeで片方の失敗が他方の永続化を破壊しない。

完了条件:
- 新規Writeの標準経路がCore Admissionに一本化される。
- Legacy APIは明示的に隔離される。
- 移行状態が文書とCIで追跡可能。

### Phase 8: Conformance, quality gates and performance

**目的:** 仕様適合性、Projector意味品質、Core Integrity、実機性能を独立して判定する。

作業:
- v1.1.1 Conformance MatrixをテストケースIDと実装箇所に対応付ける。
- Minimal Contract、Graph Lifecycle、Atomicity、Replay、QIF、Streaming、Resource Controlの独立Suiteを構築する。
- 独立・Adjudicated Gold CorpusでProjectorのCandidate Recall / Precision、誤関連付け、No-target判断を測定する。
- Core IntegrityではGraph Digest、Decision Digest、Journal Watermark、Replay一致、ID / Membership / Lineageを検証する。
- Aggregate Gateは全必須GateがPASSの場合のみPASSとする。FAILとNOT_RUNはどちらも不合格。
- Model / Projector Profile / Corpus / Commit SHA / Schema Versionの同一性を照合する。
- Performance Gateでは宣言したHardware、Compiler、Build Type、Dataset、Concurrency、Budgetを記録する。
- Throughput、p50 / p95 / p99、Peak RSS、Transient High-water、Queue Depth、Journal Growth、Replay Timeを計測する。
- CI成功を実機性能保証と混同しない。

完了条件:
- Conformance Matrixの必須項目が全て実行済み。
- Core Integrity GateとProjector Semantic Quality Gateが独立してPASS。
- Aggregate Gateが同一Commit / Profile / Corpus / Schemaを確認してPASS。
- 性能値は測定条件とともに報告される。

## 4. Cross-phase acceptance gates

| Gate | 合格条件 | 不合格時の扱い |
|---|---|---|
| Contract Gate | C++ / Python / Schema / Fixtureの契約一致 | Phase 1へ戻す |
| Observation Gate | 完全性・Version・UNKNOWNの正しい伝播 | Phase 2へ戻す |
| Decision Gate | 決定論的Decisionと永続Trace | Phase 3へ戻す |
| Graph Gate | Information / Provisional / Core Weightの整合 | Phase 4へ戻す |
| Atomicity Gate | 単一Commit、障害注入、Replay一致 | Phase 5へ戻す |
| QIF Gate | Core管理、Focus境界、Deferredの整合 | Phase 6へ戻す |
| Migration Gate | Legacy隔離、新標準経路の一意性 | Phase 7へ戻す |
| Aggregate Gate | 全必須Gate PASS、NOT_RUNなし | リリース不可 |

Phase間の順序は原則として維持する。後続Phaseの実装を先行しても、前段Gateを迂回して標準経路へ接続しない。

## 5. Recommended repository organization

既存の命名・配置を尊重しつつ、責務を次の単位へ整理する。実際のファイル名は実装前のコード確認で確定する。

| Responsibility | Proposed module boundary |
|---|---|
| Wire contract | Minimal Projection types / Envelope / Schema |
| Inventory | Read-only Cluster Inventory / Revision |
| Admission validation | Admission Gateway / Idempotency / Stale Revision |
| Graph observation | Observation snapshot / Completeness |
| Internal cognition | Signal Builder / Signal provenance |
| Decision | Cognitive Bias policy / Decision Record / Codec |
| Graph mutation | Information / Cluster Lifecycle / Membership |
| Transaction | Core Admission Coordinator / Event preparation |
| Persistence | Event Journal / Replay / Snapshot |
| Attention | Question / Interest / Focus |
| Compatibility | Legacy Projector Adapter / Legacy API |
| Verification | Conformance / Gold Corpus / Core Integrity / Performance |

## 6. Migration and compatibility policy

- v1.0以前の仕様書・Journal Recordは歴史的契約として保持する。
- 既存Journalを破壊的に書き換えず、Reader / Replay側で互換性を維持する。
- 新Schemaの書き込みと旧Schemaの読み取りを分離する。
- Legacy Structured ProjectionはOptional Enrichmentとして残せるが、Minimal Admissionの必須条件にしない。
- Shadow Modeは比較・監査用であり、二重Commitを許さない。
- 旧経路の削除は、新経路のConformance、Replay、下流API移行が完了してから行う。
- Public APIの破壊的変更はVersioningとMigration Noteを伴わせる。

## 7. Execution priorities

優先順位は次のとおり。

1. Phase 0: Baselineと既知CI障害の固定・修正
2. Phase 1: Minimal Projection Contractの正規化
3. Phase 2: Graph ObservationとInternal Signal Builder
4. Phase 3: Immutable Cognitive Decision Trace
5. Phase 4: ContextGraphのInformation / Provisional / Membership整合
6. Phase 5: Atomic Core Admission Coordinator
7. Phase 6: Question / Interest / Focus統合
8. Phase 7: Legacy IsolationとAPI移行
9. Phase 8: Conformance / Quality / Performance Gate

最優先の縦断スライスは、単一のMinimal Projectionを受け取り、CoreがGraphからSignalを作り、Decisionを確定し、InformationとMembershipを一つのJournal Transactionで保存し、再起動Replayで同一Digestを再現すること。この縦断スライスを先に成立させ、その後にQIFと拡張APIを広げる。

## 8. Definition of Done

v1.1.1のリファクタ完了は、次の全条件を満たした時点とする。

- Minimal Projectionの3意味フィールドとOperational Envelopeが全実装入口で一致。
- CoreがGraph Observationから内部Signalを生成。
- UNKNOWNとIncomplete Observationが正しく扱われる。
- Cognitive BiasがClassificationとMembership WeightをCore内部で決定。
- Decision TraceがImmutableかつReplay可能。
- InformationとMembershipがProvisionalを含めて必ずAtomicに永続化。
- Journal Replay / Snapshot RestoreでGraph DigestとDecision Digestが一致。
- Question / Interest / FocusがCore管理の注意制御として動作。
- Legacy Projector主導経路が隔離され、新規Admissionの標準経路ではない。
- Conformance、Core Integrity、Projector Quality、Aggregate Gateが全てPASS。
- 実機性能は測定条件とともに別途報告されている。

本書のチェックリストは実装の進捗に合わせて更新する。チェック済みの判定には、対応するCommit、テスト名、CI Runまたは測定結果を必ず紐付ける。単にコードが存在することやSchema Validationが通ることだけでは完了扱いにしない。

## 9. Related documents

- Normative specification: `docs/surge/SPECIFICATION_v1.1.md`
- Cognitive Bias design: `docs/surge/COGNITIVE_BIAS_ENGINE_v0.1.md`
- Implementation map: `docs/surge/IMPLEMENTATION_MAP_v1.1.md`

Related documents should be updated only when implementation changes make their current status or API description inaccurate. This plan does not supersede the normative specification.


## 6. Execution log

### 2026-12-06 checkpoint

- Phase 0: corrected the Cognitive Bias Focus-isolation test condition; fixed the missing `pathlib.Path` import in the v1.1 Python adapter; corrected the CPU Projector benchmark summary f-string. Full workflow verification is pending for the latest branch head.
- Phase 1: added a C++ revisioned inventory snapshot contract and distinct stale-revision / unknown-target errors; added equivalent Python inventory validation and C++ / Python tests. This is a validation primitive, not yet connected to the production Admission Gateway or Coordinator. Cross-language execution of the same fixture and C / Python native bridge integration remain open.
- Phase 2 groundwork: full, unbudgeted `ContextGraph::observe_cognition()` now marks its snapshot complete and has a regression assertion for completeness and state version. Internal graph-derived signal calculation, per-signal provenance and incomplete-observation rejection remain open.
- No changes have yet completed Phases 3 through 8. In particular, no immutable Decision Record, atomic Core Admission Coordinator, Information node lifecycle, Provisional Singleton, QIF ownership migration or aggregate release gate completion is claimed.

The execution log records code changes only. CI evidence must be recorded against the exact commit SHA after the workflows finish.
