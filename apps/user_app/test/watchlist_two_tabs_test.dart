import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:janus_user_app/final_watchlist.dart';
import 'package:janus_user_app/main.dart' as legacy;

class WatchListApi extends legacy.Api {
  WatchListApi() : super('test');
  final calls = <String>[];

  @override
  Future<dynamic> get(String path) async {
    calls.add(path);
    if (path == '/api/v1/me/watchlist') {
      return [
        {
          'symbol': '2330',
          'stock_name': '台積電',
          'tier': 'A',
          'version': 4,
          'sort_order': 1,
          'held': true,
          'market_price': '1000',
          'price_status': 'available',
          'quote_state': 'intraday',
          'change': '10',
          'previous_close': '990',
          'change_percent': '0.0101',
          'price_date': '2026-12-21',
          'tier_confirmed': true,
          'target_price': '1100',
          'in_market': true,
        },
        {
          'symbol': '2327',
          'stock_name': '國巨',
          'tier': 'B',
          'version': 4,
          'sort_order': 2,
          'held': false,
          'market_price': '411',
          'price_status': 'stale',
          'quote_state': 'stale',
          'price_date': '2026-12-18',
          'change': '-5',
          'change_percent': '-0.012',
          'tier_confirmed': true,
          'in_market': false,
        },
      ];
    }
    return {};
  }
}

void main() {
  void phone(WidgetTester tester, {Size size = const Size(390, 844)}) {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
  }

  testWidgets('Default Watchlist shows compact four-column list without intraday or kline fetches',
      (tester) async {
    phone(tester);
    final api = WatchListApi();
    String? opened;
    await tester.pumpWidget(MaterialApp(
      home: FinalWatchlistPage(api, onOpenStock: (s) => opened = s),
    ));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('watchlist-card-wall')), findsOneWidget);
    expect(find.byKey(const ValueKey('watch-row-2330')), findsOneWidget);
    expect(find.byKey(const ValueKey('watch-row-2327')), findsOneWidget);
    expect(find.byKey(const Key('watch-tab-live')), findsNothing);
    expect(find.byKey(const Key('watch-tab-longterm')), findsNothing);
    expect(find.byKey(const Key('watch-stock-picker')), findsNothing);
    expect(find.text('已退出有效名冊 · 仍保留關注'), findsOneWidget);
    expect(api.calls, ['/api/v1/me/watchlist']);
    expect(api.calls.where((p) => p.contains('intraday') || p.contains('kline')), isEmpty);

    // Toggle to list mode and verify 4-column table header still works.
    await tester.tap(find.byKey(const Key('watch-view-toggle')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('watchlist-single-row-header')), findsOneWidget);
    await tester.tap(find.byKey(const Key('watch-view-toggle')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('watchlist-card-wall')), findsOneWidget);

    await tester.tap(find.byKey(const ValueKey('watch-row-2330')));
    await tester.pumpAndSettle();
    expect(opened, '2330');

    await tester.tap(find.byKey(const Key('watch-filter-B')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('watch-row-2330')), findsNothing);
    expect(find.byKey(const ValueKey('watch-row-2327')), findsOneWidget);

    await tester.ensureVisible(find.byKey(const Key('watch-filter-HELD')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('watch-filter-HELD')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('watch-row-2330')), findsOneWidget);
    expect(find.byKey(const ValueKey('watch-row-2327')), findsNothing);

    expect(tester.takeException(), isNull);
  });

  testWidgets('Watchlist management toggles edit/remove actions and reorder mode only under ALL filter',
      (tester) async {
    phone(tester);
    await tester.pumpWidget(MaterialApp(home: FinalWatchlistPage(WatchListApi())));
    await tester.pumpAndSettle();

    expect(find.byTooltip('調整觀察池與鎖定'), findsNothing);
    expect(find.byTooltip('移除關注'), findsNothing);
    await tester.tap(find.byKey(const Key('watch-manage-toggle')));
    await tester.pumpAndSettle();

    expect(find.byType(ReorderableListView), findsOneWidget);
    expect(find.byTooltip('調整觀察池與鎖定'), findsNWidgets(2));
    expect(find.byTooltip('移除關注'), findsNWidgets(2));

    await tester.tap(find.byKey(const Key('watch-filter-A')));
    await tester.pumpAndSettle();
    expect(find.byType(ReorderableListView), findsNothing);
    expect(find.text('切換回「全部」即可拖曳排序'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Compact watchlist renders cleanly at 320px and 200% text scale',
      (tester) async {
    phone(tester, size: const Size(320, 720));
    await tester.pumpWidget(
      MaterialApp(
        builder: (context, child) => MediaQuery(
          data: MediaQuery.of(context).copyWith(
            textScaler: const TextScaler.linear(2.0),
          ),
          child: child!,
        ),
        home: FinalWatchlistPage(WatchListApi()),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('watch-row-2330')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Inactive watchlist does not fetch owner or public history',
      (tester) async {
    final api = WatchListApi();
    await tester.pumpWidget(MaterialApp(home: FinalWatchlistPage(api, active: false)));
    await tester.pumpAndSettle();
    expect(api.calls, isEmpty);
  });
}
