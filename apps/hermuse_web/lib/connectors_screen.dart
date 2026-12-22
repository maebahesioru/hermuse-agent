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

/// Connectors page: connected accounts + available apps + multi-account add.
class HermuseConnectors extends StatefulComponent {
  const HermuseConnectors({required this.instance, super.key});

  final HermesInstance instance;

  @override
  State<HermuseConnectors> createState() => _HermuseConnectorsState();

  @css
  // ignore: unused_element
  static List<StyleRule> get styles => [
    ...hermuseRouteStyles,
    css('.hermuse-conn-card').styles(
      display: .flex,
      flexDirection: .column,
      gap: .all(YsSpace.md.px),
      padding: .all(YsSpace.lg.px),
      radius: .circular(YsRadius.bubble.px),
      backgroundColor: .variable('--paper'),
      margin: .only(bottom: YsSpace.lg.px),
    ),
    css('.hermuse-conn-row').styles(
      display: .flex,
      flexWrap: .wrap,
      alignItems: .end,
      gap: .all(YsSpace.sm.px),
    ),
    css('.hermuse-conn-field').styles(width: 210.px, maxWidth: 100.percent),
    css('.hermuse-conn-pre').styles(
      fontSize: 12.px,
      whiteSpace: .preWrap,
      margin: .zero,
    ),
    css('.hermuse-conn-msg').styles(
      color: .variable('--content-muted'),
      fontSize: 13.px,
      margin: .zero,
      whiteSpace: .preWrap,
    ),
  ];
}

class _HermuseConnectorsState extends State<HermuseConnectors> {
  String _accounts = '';
  String _catalog = '';
  String _app = 'gmail';
  String _alias = '';
  String _msg = '';
  bool _busy = false;

  String get _base {
    final s = component.instance.baseUrl.toString();
    return s.endsWith('/') ? s.substring(0, s.length - 1) : s;
  }

  @override
  void initState() {
    super.initState();
    if (kIsWeb) unawaited(_load());
  }

  Future<String> _getText(String path) async {
    final r = await http.get(Uri.parse('$_base/api/plugins/hermuse$path'));
    if (r.statusCode < 200 || r.statusCode >= 300) {
      return 'HTTP ${r.statusCode}';
    }
    final d = jsonDecode(r.body);
    return (d is Map ? (d['output'] ?? '') : '').toString();
  }

  Future<void> _load() async {
    try {
      final results = await Future.wait([
        _getText('/tools/connectors'),
        _getText('/tools/connectors/list'),
      ]);
      if (!mounted) return;
      setState(() {
        _accounts = results[0];
        _catalog = results[1];
      });
    } catch (e) {
      if (mounted) setState(() => _accounts = 'エラー: $e');
    }
  }

  Future<void> _post(String path, Map<String, Object?> body) async {
    final res = await http.post(
      Uri.parse('$_base/api/plugins/hermuse$path'),
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );
    if (res.statusCode < 200 || res.statusCode >= 300) {
      throw StateError('HTTP ${res.statusCode}: ${res.body}');
    }
    final d = jsonDecode(res.body);
    return;
  }

  Future<void> _connect() async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _msg = '接続を開始中…';
    });
    try {
      final res = await http.post(
        Uri.parse('$_base/api/plugins/hermuse/tools/connectors/connect'),
        headers: {'Content-Type': 'application/json'},
        body: jsonEncode({'app': _app.trim(), 'alias': _alias.trim()}),
      );
      final d = res.statusCode >= 200 && res.statusCode < 300
          ? jsonDecode(res.body)
          : null;
      final url = d is Map ? d['url'] as String? : null;
      if (url != null && url.isNotEmpty) {
        web.window.open(url, '_blank');
        setState(() => _msg = '開いたリンクで認証して。完了後に「更新」で確認できる');
      } else {
        setState(() =>
            _msg = '状態: ${d is Map ? d['state'] : res.statusCode} ${d is Map ? d['output'] ?? '' : ''}');
      }
    } catch (e) {
      setState(() => _msg = 'エラー: $e');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Component build(BuildContext context) {
    if (!kIsWeb) {
      return div(classes: 'hermuse-route', [
        div(classes: 'hermuse-route-column', [
          h1(classes: 'hermuse-route-title', [.text('コネクター')]),
          p(classes: 'hermuse-route-sub', [.text('Web 版でのみ使えます。')]),
        ]),
      ]);
    }
    return div(classes: 'hermuse-route', [
      div(classes: 'hermuse-route-column', [
        h1(classes: 'hermuse-route-title', [.text('コネクター')]),
        p(classes: 'hermuse-route-sub', [
          .text('エージェントがあなたの代わりに使用できるアプリとアカウント。'),
        ]),

        div(classes: 'hermuse-conn-card', [
          h2(classes: 'hermuse-route-section-head', [.text('接続済みアカウント')]),
          p(classes: 'hermuse-conn-pre', [
            .text(_accounts.isEmpty ? '読み込み中…' : _accounts),
          ]),
          div(classes: 'hermuse-conn-row', [
            YsButton.neutral(
              label: '更新',
              onPressed: () => unawaited(_load()),
            ),
          ]),
        ]),

        div(classes: 'hermuse-conn-card', [
          h2(classes: 'hermuse-route-section-head', [.text('アカウントを追加（複垢）')]),
          p(classes: 'hermuse-route-sub', [
            .text('アプリ名と別名を入れて「追加」→ OAuth のリンクが開きます。'),
          ]),
          div(classes: 'hermuse-conn-row', [
            div(classes: 'hermuse-conn-field', [
              YsInputBox(
                value: _app,
                onChanged: (v) => setState(() => _app = v),
                label: 'アプリ',
                placeholder: 'gmail',
                name: 'app',
              ),
            ]),
            div(classes: 'hermuse-conn-field', [
              YsInputBox(
                value: _alias,
                onChanged: (v) => setState(() => _alias = v),
                label: '別名（複垢）',
                placeholder: 'work',
                name: 'alias',
              ),
            ]),
            YsButton.primary(
              label: '追加',
              onPressed: _busy || _app.trim().isEmpty
                  ? null
                  : () => unawaited(_connect()),
            ),
          ]),
          if (_msg.isNotEmpty)
            p(classes: 'hermuse-conn-msg', [.text(_msg)]),
        ]),

        div(classes: 'hermuse-conn-card', [
          h2(classes: 'hermuse-route-section-head', [.text('利用可能なアプリ')]),
          p(classes: 'hermuse-conn-pre', [
            .text(_catalog.isEmpty ? '読み込み中…' : _catalog),
          ]),
        ]),
      ]),
    ]);
  }
}
