# Hermuse Agent（日本語フォーク）

> 本家: [yellow-stick/hermuse-agent](https://github.com/yellow-stick/hermuse-agent) ／ このリポジトリは **maebahesioru の個人フォーク**（AGPL-3.0 のまま）。
> 本家の原文は [README.en.md](README.en.md) を参照。

Muse 風の Hermes Agent クライアント。**Linux と Android のネイティブアプリ（Flutter）** として動く。エージェントの Feed / Ideas / Goals / Library を Hermes プラグイン（`hermuse`）で持ち、チャット・承認・サイドチャット・エージェント専用コンピュータをまとめて扱う。

## このフォークの変更点

- **Hermes 1.0 系対応**（本家は 0.21.x 固定）
  - バージョン判定を 1.0.x に変更（`supportedHermesLine` / `hermesVersionSupported` / 文言 / `plugin.yaml` の `requires_hermes`）
  - Hermes 1.0.7 の canonical dispatcher が `session.resume` の `eager_build`・`close_on_disconnect` を `4001 invalid_params` で拒否するため、送信から除去
  - プラグイン取得元をこのフォークに差し替え（`maebahesioru/hermuse-agent/hermes-plugin/hermuse`）
- **Android release ビルドの修正**
  - `INTERNET` 権限を main manifest に追加（本家は debug/profile にしか無く、release APK が通信できなかった）
  - `usesCleartextTraffic="true"`（開発用。http のダッシュボードへ接続するため）
- **Connectors 画面を実装**（Settings → Connectors）
  - Hermes の hosted connector RPC（`connectors.list` / `connectors.catalog` / `connectors.connect` / `connectors.operation.status`）を使用
  - Connect → ブラウザで OAuth → 完了をポーリング。`available=false` なら Nous Portal サインイン（`hermes auth upgrade`）を案内
- 日本語 README 追加

## 機能

- **メインチャットとサイドチャット** — あなたを知っている会話＋旅行・引っ越し・プロジェクト用のサイドチャット
- **Activity / Approvals / Automations** — やったことの記録、送る前の承認、スケジュール実行の管理
- **Feed / Ideas / Goals / Library** — 日次のフィード、提案、見守る目標、作ったものの置き場
- **モデル** — Hermes ネイティブ対応のほか、ローカルブリッジ経由の各種サブスク、OpenAI / Anthropic 互換エンドポイント
- **エージェント専用の Linux デスクトップ** — Browser カード・ライブビュー・「Take control」で操作を引き継げる
- **Connectors** — Hermes ホストの Nous Portal コネクタ（OAuth はブラウザで完結）

## 対応プラットフォーム

| プラットフォーム | 状態 |
| --- | --- |
| Linux（Flutter ネイティブ） | ビルド成功（x86_64 release bundle）。動作確認は主に Android エミュレータ側 |
| Android（Flutter ネイティブ） | APK ビルド・エミュレータで動作確認済み |
| macOS / Windows / iOS / Web | 本家のコードがそのまま残っている |

## ビルド

前提: Flutter 3.47.x（Dart 3.13+）、JDK 21（Android）、Android SDK（platform 35 など）。

```bash
git clone https://github.com/maebahesioru/hermuse-agent.git
cd hermuse-agent

# 初回のみ
dart pub global activate melos
export PATH="$HOME/development/flutter/bin:$HOME/.pub-cache/bin:$PATH"
flutter pub get

# Linux（ネイティブ）
cd apps/hermuse_app
flutter build linux --release
# → build/linux/x64/release/bundle/hermuse_app

# Android（ネイティブ APK）
export JAVA_HOME=/usr/lib/jvm/java-21-openjdk
flutter build apk --release
# → build/app/outputs/flutter-apk/app-release.apk
```

補足:
- 既定の `java` が 1.8 のことがあるので `JAVA_HOME` は 21 を明示する。
- 環境によっては `flutter` が PATH に無いので毎回 export する。

## リリース（GitHub Releases）

`.github/workflows/fork-release.yml` が **Linux リリース Bundle（tar.gz）** と **Android APK** をビルドして Releases に添付する。

- トリガー: `fork-v*` タグの push、または手動実行（workflow_dispatch）
- 添付ファイル: `hermuse-linux-x64.tar.gz` / `hermuse-android.apk`

```bash
git tag fork-v0.1.0
git push origin fork-v0.1.0
# もしくは
gh workflow run fork-release.yml
```

## 使い方

1. アプリを起動 → 「Connect to a machine」
2. Hermes のダッシュボード URL を入力（例: `http://<host>:9119`）
3. dashboard のアカウントでサインイン
4. 初回セットアップの「Install Hermuse on this Hermes」→ セキュリティスキャンの同意 → プラグイン導入
5. Settings → Connectors からコネクタを接続（要 Nous Portal ログイン）

## 既知の注意

- Hermes は **1.0.x** 前提（`>=1.0.0,<1.1`）。Hermes 側の `dashboard.basic_auth` を変更した場合は `hermes-dashboard.service` の再起動が必要（設定を読み直さないため）。
- Android 版は cleartext HTTP を許可している（開発用途）。本番は HTTPS で使うこと。
- 本家のリリースワークフローは canonical リポジトリ専用のため、フォークでは `fork-release.yml` を使う。

## ライセンス

AGPL-3.0-only（本家と同じ）。Copyright は本家のまま。上流: [yellow-stick/hermuse-agent](https://github.com/yellow-stick/hermuse-agent)
