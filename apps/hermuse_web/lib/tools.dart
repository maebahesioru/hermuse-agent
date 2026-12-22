import 'dart:async';
import 'dart:convert';

import 'package:hermes_client/hermes_client.dart';
import 'package:http/http.dart' as http;
import 'package:jaspr/dom.dart';
import 'package:jaspr/jaspr.dart';
import 'package:universal_web/web.dart' as web;
import 'package:yellow_stick_ui_core/yellow_stick_ui_core.dart';
import 'package:yellow_stick_ui_web/yellow_stick_ui_web.dart';

import 'route_styles.dart';

/// Hermuse Web tools page: voice call, phone/SMS, real browser, network.
class HermuseTools extends StatefulComponent {
  const HermuseTools({required this.instance, super.key});

  final HermesInstance instance;

  @override
  State<HermuseTools> createState() => _HermuseToolsState();

  @css
  // ignore: unused_element
  static List<StyleRule> get styles => [
    ...hermuseRouteStyles,
    css('.hermuse-tool-card').styles(
      display: .flex,
      flexDirection: .column,
      gap: .all(YsSpace.md.px),
      padding: .all(YsSpace.lg.px),
      radius: .circular(YsRadius.bubble.px),
      backgroundColor: .variable('--paper'),
      margin: .only(bottom: YsSpace.lg.px),
    ),
    css('.hermuse-tool-row').styles(
      display: .flex,
      flexWrap: .wrap,
      alignItems: .end,
      gap: .all(YsSpace.sm.px),
    ),
    css('.hermuse-tool-field').styles(width: 220.px, maxWidth: 100.percent),
    css('.hermuse-tool-field input').styles(width: 100.percent, minWidth: .zero),
    css('.hermuse-tool-field textarea').styles(width: 100.percent, minWidth: .zero),
    css('.hermuse-tool-grow').styles(flex: .grow(1), minWidth: 200.px),
    css('.hermuse-tool-msg').styles(
      color: .variable('--content-muted'),
      fontSize: 13.px,
      margin: .zero,
      whiteSpace: .preWrap,
    ),
    css('.hermuse-tool-peer').styles(
      padding: .symmetric(vertical: 6.px, horizontal: 10.px),
      radius: .circular(YsRadius.pill.px),
      backgroundColor: .variable('--paper-clear'),
    ),
  ];
}

class _HermuseToolsState extends State<HermuseTools> {
  String _number = '';
  String _smsText = '';
  String _inviteIn = '';
  String _inviteLabel = '';
  String _msg = '';
  bool _busy = false;
  String _mediaPrompt = '';
  String _mediaMsg = '';
  String? _mediaImage;
  String? _mediaVideo;
  bool _mediaBusy = false;
  String _connectorsOut = '';
  String _ideasMsg = '';
  String _connApp = 'gmail';
  String _connAlias = '';
  String _connMsg = '';
  bool _connBusy = false;
  String? _inviteCode;
  List<Map<String, Object?>> _peers = const [];

  String get _base {
    final s = component.instance.baseUrl.toString();
    return s.endsWith('/') ? s.substring(0, s.length - 1) : s;
  }

  @override
  void initState() {
    super.initState();
    if (kIsWeb) unawaited(_loadNetwork());
  }

  Future<Map<String, Object?>> _post(
    String path,
    Map<String, Object?> body,
  ) async {
    final res = await http.post(
      Uri.parse('$_base/api/plugins/hermuse$path'),
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw StateError('HTTP ${res.statusCode}: ${res.body}');
    }
    final d = jsonDecode(res.body);
    return d is Map
        ? d.map((k, v) => MapEntry('$k', v))
        : <String, Object?>{};
  }

  Future<void> _loadNetwork() async {
    try {
      final r = await http.get(
        Uri.parse('$_base/api/plugins/hermuse/tools/network'),
      );
      if (r.statusCode != 200) return;
      final d = jsonDecode(r.body);
      if (d is! Map) return;
      final peers = d['peers'] as List? ?? const [];
      if (!mounted) return;
      setState(() {
        _peers = [
          for (final p in peers)
            if (p is Map) p.map((k, v) => MapEntry('$k', v)),
        ];
        final inv = d['invite'];
        if (inv is Map) _inviteCode = inv['code'] as String?;
      });
    } catch (_) {}
  }

  Future<void> _act(
    Future<Map<String, Object?>> Function() run,
    String okText,
  ) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _msg = '実行中…';
    });
    try {
      final r = await run();
      final ok = r['ok'] != false;
      final out = r['output'];
      setState(() => _msg = ok ? okText : '失敗: ${out ?? r}');
    } catch (e) {
      setState(() => _msg = 'エラー: $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _openVoice() {
    web.window.open(
      '$_base/api/plugins/hermuse/voice/call',
      '_blank',
    );
  }

  Future<void> _generateMedia(bool video) async {
    if (_mediaBusy) return;
    final prompt = _mediaPrompt.trim();
    if (prompt.isEmpty) return;
    setState(() {
      _mediaBusy = true;
      _mediaMsg = video ? '動画を生成中…（数分かかります）' : '画像を生成中…（数分かかります）';
    });
    try {
      final r = await _post(
        video ? '/tools/media/video' : '/tools/media/image',
        {'prompt': prompt},
      );
      if (r['ok'] == true) {
        final mime = r['mime'] as String? ?? 'image/png';
        final url = 'data:$mime;base64,${r['data']}';
        setState(() {
          if (video) {
            _mediaVideo = url;
            _mediaImage = null;
          } else {
            _mediaImage = url;
            _mediaVideo = null;
          }
          _mediaMsg = '生成しました';
        });
      } else {
        setState(() => _mediaMsg = '失敗: ${r['error'] ?? r}');
      }
    } catch (e) {
      setState(() => _mediaMsg = 'エラー: $e');
    } finally {
      if (mounted) setState(() => _mediaBusy = false);
    }
  }

  Future<void> _loadConnectors() async {
    setState(() => _connectorsOut = '読み込み中…');
    try {
      final r = await http.get(
        Uri.parse('$_base/api/plugins/hermuse/tools/connectors'),
      );
      final d = jsonDecode(r.body);
      setState(() => _connectorsOut =
          (d is Map ? (d['output'] ?? '') : '').toString());
    } catch (e) {
      setState(() => _connectorsOut = 'エラー: $e');
    }
  }

  Future<void> _proposeIdeas() async {
    setState(() => _ideasMsg = '提案を依頼中…');
    try {
      final r = await _post('/tools/ideas/propose', {});
      setState(() => _ideasMsg = r['ok'] == true
          ? '提案ジョブを起動しました（アイデア欄に反映されます）'
          : '失敗: ${r['output'] ?? r}');
    } catch (e) {
      setState(() => _ideasMsg = 'エラー: $e');
    }
  }

  Future<void> _connectConnector() async {
    if (_connBusy) return;
    setState(() {
      _connBusy = true;
      _connMsg = '接続を開始中…';
    });
    try {
      final r = await _post('/tools/connectors/connect', {
        'app': _connApp.trim(),
        'alias': _connAlias.trim(),
      });
      final url = r['url'] as String?;
      if (url != null && url.isNotEmpty) {
        web.window.open(url, '_blank');
        setState(() =>
            _connMsg = '開いたリンクで認証して。完了後に「アカウントを表示」で確認できる');
      } else {
        setState(() =>
            _connMsg = '状態: ${r['state']} ${r['output'] ?? ''}');
      }
    } catch (e) {
      setState(() => _connMsg = 'エラー: $e');
    } finally {
      if (mounted) setState(() => _connBusy = false);
    }
  }

  @override
  Component build(BuildContext context) {
    if (!kIsWeb) {
      return div(classes: 'hermuse-route', [
        div(classes: 'hermuse-route-column', [
          h1(classes: 'hermuse-route-title', [.text('ツール')]),
          p(classes: 'hermuse-route-sub', [.text('Web 版でのみ使えます。')]),
        ]),
      ]);
    }
    return div(classes: 'hermuse-route', [
      div(classes: 'hermuse-route-column', [
        h1(classes: 'hermuse-route-title', [.text('ツール')]),
        p(classes: 'hermuse-route-sub', [
          .text('通話・電話/SMS・実ブラウザ・Hermuse ネットワーク'),
        ]),

        // --- 音声通話 ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [.text('音声通話')]),
          p(classes: 'hermuse-route-sub', [
            .text('Whisper → Hermes → Irodori TTS のローカル音声通話を開きます。'),
          ]),
          div(classes: 'hermuse-tool-row', [
            YsButton.primary(label: '通話を開く', onPressed: _openVoice),
          ]),
        ]),

        // --- 画像・動画生成 ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [.text('画像・動画生成')]),
          p(classes: 'hermuse-route-sub', [
            .text('Muse ブリッジ（Hermuse の media provider）で画像・動画を作ります。'),
          ]),
          YsTextBox(
            value: _mediaPrompt,
            onChanged: (v) => setState(() => _mediaPrompt = v),
            label: 'プロンプト',
            minHeight: 80,
            maxHeight: 200,
          ),
          div(classes: 'hermuse-tool-row', [
            YsButton.primary(
              label: '画像を生成',
              onPressed: _mediaBusy || _mediaPrompt.trim().isEmpty
                  ? null
                  : () => unawaited(_generateMedia(false)),
            ),
            YsButton.neutral(
              label: '動画を生成',
              onPressed: _mediaBusy || _mediaPrompt.trim().isEmpty
                  ? null
                  : () => unawaited(_generateMedia(true)),
            ),
          ]),
          if (_mediaMsg.isNotEmpty)
            p(classes: 'hermuse-tool-msg', [.text(_mediaMsg)]),
          if (_mediaImage != null) img(src: _mediaImage!, alt: '生成した画像'),
          if (_mediaVideo != null) video([], controls: true, src: _mediaVideo!),
        ]),

        // --- 電話 / SMS ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [.text('電話・SMS')]),
          p(classes: 'hermuse-route-sub', [
            .text('クラウド電話（Waydroid）から発信／SMS 送信します。1回ごとに確認があります。'),
          ]),
          div(classes: 'hermuse-tool-row', [
            div(classes: 'hermuse-tool-field', [
              YsInputBox(
                value: _number,
                onChanged: (v) => setState(() => _number = v),
                placeholder: '+81 90 ...',
                label: '電話番号',
                name: 'tel',
              ),
            ]),
            YsButton.primary(
              label: '発信',
              onPressed: _busy || _number.trim().isEmpty
                  ? null
                  : () => unawaited(
                      _act(
                        () => _post('/tools/phone/call', {
                          'number': _number.trim(),
                        }),
                        '発信しました',
                      ),
                    ),
            ),
          ]),
          div(classes: 'hermuse-tool-row', [
            div(classes: 'hermuse-tool-grow', [
              YsInputBox(
                value: _smsText,
                onChanged: (v) => setState(() => _smsText = v),
                placeholder: 'SMS 本文',
                label: 'SMS 本文',
                name: 'sms',
              ),
            ]),
            YsButton.neutral(
              label: 'SMS 送信',
              onPressed: _busy ||
                      _number.trim().isEmpty ||
                      _smsText.trim().isEmpty
                  ? null
                  : () => unawaited(
                      _act(
                        () => _post('/tools/phone/sms', {
                          'number': _number.trim(),
                          'text': _smsText.trim(),
                        }),
                        'SMS を送信しました',
                      ),
                    ),
            ),
          ]),
        ]),

        // --- 実ブラウザ ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [.text('実ブラウザ')]),
          p(classes: 'hermuse-route-sub', [
            .text('brave-real（CDP 9250 + 拡張ブリッジ 9270）を起動／停止します。'),
          ]),
          div(classes: 'hermuse-tool-row', [
            YsButton.primary(
              label: '起動',
              onPressed: _busy
                  ? null
                  : () => unawaited(
                      _act(
                        () => _post('/tools/realbrowser/start', {}),
                        '実ブラウザを起動しました',
                      ),
                    ),
            ),
            YsButton.neutral(
              label: '停止',
              onPressed: _busy
                  ? null
                  : () => unawaited(
                      _act(
                        () => _post('/tools/realbrowser/stop', {}),
                        '実ブラウザを停止しました',
                      ),
                    ),
            ),
          ]),
        ]),

        // --- Hermuse ネットワーク ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [
            .text('Hermuse ネットワーク (β)'),
          ]),
          p(classes: 'hermuse-route-sub', [
            .text('Muse Network 相当の入口。招待コードを発行して相手と交換します。'),
          ]),
          div(classes: 'hermuse-tool-row', [
            YsButton.neutral(
              label: _inviteCode == null ? '招待コードを発行' : '招待コードを再発行',
              onPressed: _busy
                  ? null
                  : () async {
                      if (_busy) return;
                      setState(() => _busy = true);
                      try {
                        final r = await _post('/tools/network/invite', {
                          'label': _inviteLabel,
                        });
                        final inv = r['invite'];
                        setState(() {
                          if (inv is Map) _inviteCode = inv['code'] as String?;
                          _msg = '招待コードを発行しました';
                        });
                      } catch (e) {
                        setState(() => _msg = 'エラー: $e');
                      } finally {
                        if (mounted) setState(() => _busy = false);
                      }
                    },
            ),
            if (_inviteCode != null)
              span(classes: 'hermuse-tool-peer', [.text(_inviteCode!)]),
          ]),
          div(classes: 'hermuse-tool-row', [
            div(classes: 'hermuse-tool-field', [
              YsInputBox(
                value: _inviteIn,
                onChanged: (v) => setState(() => _inviteIn = v),
                placeholder: 'XXXX-XXXX',
                label: '相手の招待コード',
                name: 'invite',
              ),
            ]),
            YsButton.primary(
              label: '接続',
              onPressed: _busy || _inviteIn.trim().isEmpty
                  ? null
                  : () async {
                      if (_busy) return;
                      setState(() => _busy = true);
                      try {
                        await _post('/tools/network/accept', {
                          'code': _inviteIn.trim(),
                          'label': '',
                        });
                        setState(() => _msg = 'ピアを追加しました');
                        await _loadNetwork();
                      } catch (e) {
                        setState(() => _msg = 'エラー: $e');
                      } finally {
                        if (mounted) setState(() => _busy = false);
                      }
                    },
            ),
          ]),
          if (_peers.isNotEmpty)
            div(classes: 'hermuse-tool-row', [
              for (final p in _peers)
                span(classes: 'hermuse-tool-peer', [
                  .text('${p['label'] ?? ''} ${p['code'] ?? ''}'.trim()),
                ]),
            ]),
        ]),

        // --- コネクター ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [
            .text('コネクター（複垢）'),
          ]),
          p(classes: 'hermuse-route-sub', [
            .text(
              '接続済みアカウントの一覧。複垢は `hermes connectors connect <app> --alias <name>` で追加できます。',
            ),
          ]),
          div(classes: 'hermuse-tool-row', [
            YsButton.neutral(
              label: 'アカウントを表示',
              onPressed: () => unawaited(_loadConnectors()),
            ),
          ]),
          div(classes: 'hermuse-tool-row', [
            div(classes: 'hermuse-tool-field', [
              YsInputBox(
                value: _connApp,
                onChanged: (v) => setState(() => _connApp = v),
                label: 'アプリ',
                placeholder: 'gmail',
                name: 'app',
              ),
            ]),
            div(classes: 'hermuse-tool-field', [
              YsInputBox(
                value: _connAlias,
                onChanged: (v) => setState(() => _connAlias = v),
                label: '別名（複垢）',
                placeholder: 'work',
                name: 'alias',
              ),
            ]),
            YsButton.primary(
              label: '複垢を追加',
              onPressed: _connBusy || _connApp.trim().isEmpty
                  ? null
                  : () => unawaited(_connectConnector()),
            ),
          ]),
          if (_connMsg.isNotEmpty)
            p(classes: 'hermuse-tool-msg', [.text(_connMsg)]),

          if (_connectorsOut.isNotEmpty) pre([.text(_connectorsOut)]),
        ]),

        // --- アイデア提案 ---
        div(classes: 'hermuse-tool-card', [
          h2(classes: 'hermuse-route-section-head', [.text('アイデア提案')]),
          p(classes: 'hermuse-route-sub', [
            .text('Hermuse の「アイデア」を今すぐ提案してもらいます（毎日9:00の自発提案と同じジョブ）。'),
          ]),
          div(classes: 'hermuse-tool-row', [
            YsButton.primary(
              label: '今すぐ提案してもらう',
              onPressed: _busy ? null : () => unawaited(_proposeIdeas()),
            ),
          ]),
          if (_ideasMsg.isNotEmpty)
            p(classes: 'hermuse-tool-msg', [.text(_ideasMsg)]),
        ]),

        if (_msg.isNotEmpty)
          p(classes: 'hermuse-tool-msg', [.text(_msg)]),
      ]),
    ]);
  }
}
