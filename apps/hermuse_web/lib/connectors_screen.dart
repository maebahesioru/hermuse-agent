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

/// Connectors page: every available app as a row with a connect button,
/// its description, and the connected accounts (multi-account ready).
class HermuseConnectors extends StatefulComponent {
  const HermuseConnectors({required this.instance, super.key});

  final HermesInstance instance;

  @override
  State<HermuseConnectors> createState() => _HermuseConnectorsState();

  @css
  // ignore: unused_element
  static List<StyleRule> get styles => [
    ...hermuseRouteStyles,
    css('.hermuse-conn-row').styles(
      display: .flex,
      flexWrap: .wrap,
      alignItems: .end,
      gap: .all(YsSpace.sm.px),
    ),
    css('.hermuse-conn-field').styles(width: 280.px, maxWidth: 100.percent),
    css('.hermuse-conn-msg').styles(
      color: .variable('--content-muted'),
      fontSize: 13.px,
      margin: .zero,
      whiteSpace: .preWrap,
    ),
    css('.hermuse-app-row').styles(
      display: .flex,
      alignItems: .start,
      gap: .all(YsSpace.md.px),
      padding: .all(YsSpace.md.px),
      radius: .circular(YsRadius.bubble.px),
      backgroundColor: .variable('--paper'),
      margin: .only(bottom: YsSpace.sm.px),
    ),
    css('.hermuse-app-logo').styles(
      width: 34.px,
      height: 34.px,
      radius: .circular(10.px),
      backgroundColor: .variable('--paper-clear'),
      display: .flex,
      alignItems: .center,
      justifyContent: .center,
      fontSize: 15.px,
      raw: {'flex-shrink': '0'},
    ),
    css('.hermuse-app-main').styles(
      flex: .grow(1),
      display: .flex,
      flexDirection: .column,
      gap: .all(4.px),
      raw: {'min-width': '0'},
    ),
    css('.hermuse-app-head').styles(
      display: .flex,
      flexWrap: .wrap,
      alignItems: .center,
      gap: .all(8.px),
    ),
    css('.hermuse-app-name').styles(fontSize: 15.px),
    css('.hermuse-app-slug').styles(
      fontSize: 11.px,
      color: .variable('--content-muted'),
    ),
    css('.hermuse-app-cat').styles(
      fontSize: 11.px,
      color: .variable('--content-muted'),
    ),
    css('.hermuse-app-desc').styles(fontSize: 13.px, margin: .zero),
    css('.hermuse-app-on').styles(fontSize: 11.px, color: .variable('--accent')),
    css('.hermuse-app-off').styles(
      fontSize: 11.px,
      color: .variable('--content-muted'),
    ),
    css('.hermuse-app-accounts').styles(
      display: .flex,
      flexWrap: .wrap,
      gap: .all(6.px),
    ),
    css('.hermuse-app-account').styles(
      fontSize: 11.px,
      padding: .symmetric(horizontal: 7.px, vertical: 2.px),
      radius: .circular(999.px),
      backgroundColor: .variable('--paper-clear'),
    ),
  ];
}

class _HermuseConnectorsState extends State<HermuseConnectors> {
  List<Map<String, Object?>> _apps = const [];
  bool _loading = true;
  String _q = '';
  String _msg = '';
  String? _busySlug;

  String get _base {
    final s = component.instance.baseUrl.toString();
    return s.endsWith('/') ? s.substring(0, s.length - 1) : s;
  }

  @override
  void initState() {
    super.initState();
    if (kIsWeb) unawaited(_load());
  }

  Future<void> _load() async {
    setState(() => _loading = true);
    try {
      final r = await http.get(
        Uri.parse('$_base/api/plugins/hermuse/tools/connectors/catalog'),
      );
      final d = jsonDecode(r.body);
      final raw = d is Map ? (d['apps'] as List? ?? const []) : const <Object?>[];
      final list = <Map<String, Object?>>[];
      for (final a in raw) {
        if (a is Map) list.add(a.map((k, v) => MapEntry('$k', v)));
      }
      if (!mounted) return;
      setState(() {
        _apps = list;
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _msg = 'エラー: $e';
      });
    }
  }

  Future<void> _connect(String slug, String alias) async {
    setState(() {
      _busySlug = slug;
      _msg = '$slug: 接続を開始中…';
    });
    try {
      final res = await http.post(
        Uri.parse('$_base/api/plugins/hermuse/tools/connectors/connect'),
        headers: {'Content-Type': 'application/json'},
        body: jsonEncode({'app': slug, 'alias': alias}),
      );
      final d = res.statusCode >= 200 && res.statusCode < 300
          ? jsonDecode(res.body)
          : null;
      final url = d is Map ? d['url'] as String? : null;
      if (url != null && url.isNotEmpty) {
        web.window.open(url, '_blank');
        setState(() => _msg = '$slug: 開いたリンクで認証して。完了後に「更新」で反映');
      } else {
        setState(() =>
            _msg = '$slug: ${d is Map ? (d['output'] ?? d['state']) : res.statusCode}');
        await _load();
      }
    } catch (e) {
      setState(() => _msg = 'エラー: $e');
    } finally {
      if (mounted) setState(() => _busySlug = null);
    }
  }

  void _tap(Map<String, Object?> app) {
    final slug = '${app['slug']}';
    final connected = app['connected'] == true;
    var alias = '';
    if (connected) {
      final v = web.window.prompt('複垢の別名（例: work）', '');
      if (v == null || v.trim().isEmpty) return;
      alias = v.trim();
    }
    unawaited(_connect(slug, alias));
  }

  String _accountLabel(Map a) {
    final label = '${a['label'] ?? ''}'.trim();
    final alias = '${a['alias'] ?? ''}'.trim();
    if (alias.isNotEmpty && alias != 'null') return alias;
    if (label.isNotEmpty) return label;
    return 'アカウント';
  }

  Component _appRow(Map<String, Object?> app) {
    final slug = '${app['slug']}';
    final name = '${app['name'] ?? slug}';
    final descJa = '${app['description_ja'] ?? ''}'.trim();
    final descEn = '${app['description'] ?? ''}'.trim();
    final desc = descJa.isNotEmpty && descJa != 'null'
        ? descJa
        : (descEn == 'null' ? '' : descEn);
    final catJa = '${app['category_ja'] ?? ''}'.trim();
    final catEn = '${app['category'] ?? ''}'.trim();
    final category = catJa.isNotEmpty && catJa != 'null'
        ? catJa
        : (catEn == 'null' ? '' : catEn);
    final connected = app['connected'] == true;
    final accounts = (app['accounts'] is List) ? app['accounts'] as List : const [];
    final busy = _busySlug == slug;
    return div(classes: 'hermuse-app-row', [
      div(classes: 'hermuse-app-logo', [
        .text(name.isEmpty ? '?' : name.substring(0, 1).toUpperCase()),
      ]),
      div(classes: 'hermuse-app-main', [
        div(classes: 'hermuse-app-head', [
          span(classes: 'hermuse-app-name', [.text(name)]),
          span(classes: 'hermuse-app-slug', [.text(slug)]),
          if (category.isNotEmpty && category != 'null')
            span(classes: 'hermuse-app-cat', [.text(category)]),
          connected
              ? span(classes: 'hermuse-app-on', [.text('接続済み')])
              : span(classes: 'hermuse-app-off', [.text('未接続')]),
        ]),
        if (desc.isNotEmpty && desc != 'null')
          p(classes: 'hermuse-app-desc', [.text(desc)]),
        if (accounts.isNotEmpty)
          div(classes: 'hermuse-app-accounts', [
            for (final a in accounts)
              if (a is Map)
                span(classes: 'hermuse-app-account', [.text(_accountLabel(a))]),
          ]),
      ]),
      YsButton.primary(
        label: busy ? '…' : connected ? '複垢を追加' : '接続',
        onPressed: busy ? null : () => _tap(app),
      ),
    ]);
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
    final q = _q.trim().toLowerCase();
    final visible = [
      for (final a in _apps)
        if (q.isEmpty ||
            '${a['slug']} ${a['name']} ${a['description_ja']} ${a['description']} ${a['category_ja']} ${a['category']}'
                .toLowerCase()
                .contains(q))
          a,
    ];
    final connectedCount = _apps.where((a) => a['connected'] == true).length;
    return div(classes: 'hermuse-route', [
      div(classes: 'hermuse-route-column', [
        h1(classes: 'hermuse-route-title', [.text('コネクター')]),
        p(classes: 'hermuse-route-sub', [
          .text(
            'エージェントがあなたの代わりに使えるアプリ。各アプリの「接続」からログインすると、エージェントがそのアプリを操作できるようになる。同じアプリを複垢で使うときは「複垢を追加」で別名を付ける（例: work）。',
          ),
        ]),
        div(classes: 'hermuse-conn-row', [
          div(classes: 'hermuse-conn-field', [
            YsInputBox(
              value: _q,
              onChanged: (v) => setState(() => _q = v),
              placeholder: 'アプリを検索（gmail, notion …）',
              label: '検索',
              name: 'conn-q',
            ),
          ]),
          YsButton.neutral(
            label: '更新',
            onPressed: () => unawaited(_load()),
          ),
          span(classes: 'hermuse-conn-msg', [
            .text('接続済み $connectedCount / ${_apps.length}'),
          ]),
        ]),
        if (_msg.isNotEmpty)
          p(classes: 'hermuse-conn-msg', [.text(_msg)]),
        if (_loading)
          p(classes: 'hermuse-conn-msg', [.text('読み込み中…')]),
        for (final app in visible)
          if (app['slug'] != null) _appRow(app),
      ]),
    ]);
  }
}
