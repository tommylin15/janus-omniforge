import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:janus_user_app/final_charts.dart'
    show FvKlineChart, FvPbRiverChart, FvPeRiverChart, FvYieldRiverChart;
import 'package:janus_user_app/final_visual_pages.dart';
import 'package:janus_user_app/final_visual_common.dart';
import 'package:janus_user_app/final_visual_series.dart';
import 'package:janus_user_app/main.dart' as legacy;

class FinalFakeApi extends legacy.Api {
  FinalFakeApi(this.values) : super('test');

  final Map<String, dynamic> values;
  final reads = <String>[];
  final posts = <String>[];
  final deletes = <String>[];

  @override
  Future<dynamic> get(String path) async {
    reads.add(path);
    final value = values[path];
    if (value is Exception) throw value;
    if (value == null && path.startsWith('/api/v1/me/journal/records?year=')) {
      // Existing test fixtures preserve the old four route payloads. Adapt
      // only the fake transport to the new single owner-scoped records route.
      final year = path.split('=').last;
      dynamic data(String name) {
        final row = values['/api/v1/me/journal/$name?year=$year'];
        if (row is Exception) throw row;
        return row is Map ? row['items'] ?? const <dynamic>[] :
            row ?? const <dynamic>[];
      }
      return {
        'ledger_version': 1, 'source': 'owner_ledger_derived',
        'history': data('history'), 'monthly': data('monthly-summary'),
        'symbols': data('symbol-summary'), 'annual': data('pnl'),
      };
    }
    return value ?? const [];
  }

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body) async {
    posts.add(path);
    final value = values[path] ??
        (path == '/api/v1/me/portfolio/quotes/refresh'
            ? values['/api/v1/me/portfolio/quotes']
            : null);
    if (value is Exception) throw value;
    return value ?? body;
  }

  @override
  Future<dynamic> put(String path, Map<String, dynamic> body) async => body;

  @override
  Future<dynamic> patch(String path, Map<String, dynamic> body) async => body;

  @override
  Future<dynamic> delete(String path) async {
    deletes.add(path);
    return <String, dynamic>{};
  }
}


class DelayedStockHeaderApi extends FinalFakeApi {
  DelayedStockHeaderApi(super.values);
  final firstHeader = Completer<dynamic>();
  int headerReads = 0;

  @override
  Future<dynamic> get(String path) {
    if (path == '/api/v1/public/stock-header/2330' && headerReads++ == 0) {
      reads.add(path);
      return firstHeader.future;
    }
    return super.get(path);
  }
}

class StalledWatchlistApi extends FinalFakeApi {
  StalledWatchlistApi() : super(const <String, dynamic>{});
  final Completer<dynamic> stalled = Completer<dynamic>();

  @override
  Future<dynamic> get(String path) {
    if (path == '/api/v1/me/watchlist') {
      reads.add(path);
      return stalled.future;
    }
    return super.get(path);
  }
}

class DeferredLedgerApi extends FinalFakeApi {
  DeferredLedgerApi(super.values);
  final history = Completer<dynamic>();

  @override
  Future<dynamic> get(String path) {
    if (path.startsWith('/api/v1/me/journal/records?year=')) {
      reads.add(path);
      return history.future.then((rows) => <String, dynamic>{
        'source': 'owner_ledger_derived',
        'ledger_version': 1,
        'history': rows, 'monthly': const <dynamic>[],
        'symbols': const <dynamic>[], 'annual': const <dynamic>[],
      });
    }
    return super.get(path);
  }
}

void mobileView(WidgetTester tester) {
  tester.view.physicalSize = const Size(390, 844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
}

Future<void> stockSection(WidgetTester tester, String section) async {
  final tab = find.byKey(Key('stock-section-$section'));
  if (tab.evaluate().isEmpty) {
    final scrollableState = tester.state<ScrollableState>(stockScroll);
    final delta = scrollableState.position.pixels > 0 ? -250.0 : 250.0;
    await tester.scrollUntilVisible(tab, delta, scrollable: stockScroll);
  }
  await tester.ensureVisible(tab);
  await tester.pumpAndSettle();
  await tester.tap(tab);
  await tester.pumpAndSettle();
}

Finder get stockScroll => find.descendant(
    of: find.byKey(const Key('final-stock-detail-scroll')),
    matching: find.byType(Scrollable)).first;

void main() {
  testWidgets('watchlist resume reuses an unfinished automatic read', (tester) async {
    final api = StalledWatchlistApi();
    await tester.pumpWidget(MaterialApp(home: FinalWatchlistPage(api)));
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
    tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
    await tester.pump();
    expect(api.reads.where((p) => p == '/api/v1/me/watchlist').length, 1);
    api.stalled.complete(const []);
    await tester.pumpAndSettle();
    await tester.pumpWidget(const SizedBox());
  });

  test('holdings quote caption never treats API read time as live trade time', () {
    final now = DateTime(2026, 10, 30, 13, 13);
    final oldPosition = {
      'symbol': '2382', 'price_date': '2026-10-29',
      'price_status': 'available', 'price_source': 'core_ohlcv',
      'quote_state': 'eod_final',
    };
    final blocked = holdingsQuoteStatusCaption({
      'session': 'regular', 'refresh_status': 'blocked',
      'checked_at': '2026-10-30T13:13:13+08:00',
      'positions': [oldPosition],
    }, now);
    expect(blocked, contains('盤中來源未啟用'));
    expect(blocked, contains('當日價 0/1'));
    expect(blocked, contains('最近價日 2026-10-29'));
    expect(blocked, contains('非報價時間'));

    final unavailable = holdingsQuoteStatusCaption({
      'session': 'regular', 'refresh_status': 'unavailable',
      'positions': [oldPosition],
    }, now);
    expect(unavailable, contains('盤中來源更新失敗'));

    final partial = holdingsQuoteStatusCaption({
      'session': 'regular', 'refresh_status': 'updated',
      'positions': [
        oldPosition,
        {
          'symbol': '2327', 'price_date': '2026-10-30',
          'price_status': 'available', 'price_source': 'twse_mis',
          'quote_state': 'intraday',
        },
      ],
    }, now);
    expect(partial, contains('部分持股未取得今日盤中報價'));
    expect(partial, contains('當日價 1/2'));
    expect(partial, contains('最近價日 2026-10-30'));

    final closed = holdingsQuoteStatusCaption({
      'session': 'closed', 'positions': [oldPosition],
    }, now);
    expect(closed, contains('正式／休市'));
  });


  testWidgets('Today keeps unvalidated research collapsed behind official market facts', (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/market-home': {'sections': {'taiex': {
        'status': 'available', 'as_of': '2026-10-14', 'data': {'close': '23000'}}}},
      '/api/v1/me/today-relevant': {'items': []},
      '/api/v1/public/daily-brief': {'items': [{
        'analysis_as_of': '2026-10-14', 'data': {
          'summary': '不可顯示的未驗證摘要', 'highlights': ['不可顯示的推薦'],
          'candidates': [{'symbol': '2330', 'mart_health_score': 99}]}}]},
    });
    await tester.pumpWidget(MaterialApp(home: FinalTodayPage(api)));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('today-tab-longterm')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.text('研究狀態'), 250,
        scrollable: find.byType(Scrollable).first);
    expect(find.text('模型驗證尚未完成'), findsOneWidget);
    expect(find.text('不可顯示的未驗證摘要'), findsNothing);
    expect(find.text('不可顯示的推薦'), findsNothing);
    expect(find.text('今日三件事'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Today prioritizes owner-specific highlights without blocking public market', (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/me/today-relevant': {
        'status': 'available', 'items': [
          {'symbol': '2330', 'title': '台積電：有 1 項待追蹤筆記',
           'kind': 'follow_up'}
        ]
      },
      '/api/v1/public/market-home': {
        'sections': {'taiex': {'status': 'available', 'as_of': '2026-10-08',
          'data': {'close': '23000'}}}
      },
      '/api/v1/public/daily-brief': {'items': []},
    });
    await tester.pumpWidget(MaterialApp(home: FinalTodayPage(api)));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('today-tab-longterm')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.text('與你最相關的追蹤'), 180,
      scrollable: find.byType(Scrollable).first);
    expect(find.text('與你最相關的追蹤'), findsOneWidget);
    expect(find.text('台積電：有 1 項待追蹤筆記'), findsOneWidget);
    expect(find.text('市場長期趨勢'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('390px Today keeps baseline hierarchy without Daily Brief',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/market-home': {
        'status': 'available',
        'sections': {
          'taiex': {
            'status': 'available',
            'as_of': '2026-10-02',
            'freshness_days': 0,
            'coverage': {'received_symbols': 1, 'requested_symbols': 1},
            'data': {'close': '48475.74'}
          },
          'market-activity': {
            'status': 'available',
            'as_of': '2026-10-02',
            'data': {'day_trade_shares': '1960842000'}
          },
          'institutional': {
            'status': 'available',
            'as_of': '2026-10-02',
            'data': {'foreign_net_shares': '225187325'}
          },
        }
      },
      '/api/v1/public/daily-brief': {'items': []},
    });

    await tester.pumpWidget(MaterialApp(home: FinalTodayPage(api)));
    await tester.pumpAndSettle();

    expect(find.text('今日'), findsOneWidget);
    expect(find.text('加權指數'), findsOneWidget);
    expect(find.text('櫃買指數'), findsNothing);
    await tester.tap(find.byKey(const Key('today-tab-longterm')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.text('融資餘額 · 近兩週'), 180,
        scrollable: find.byType(Scrollable).first);
    // TWSE EOD margin & institution monetary flows replace the obsolete
    // day-trade/share-count cards; the no-data state remains visible.
    expect(find.text('融資餘額 · 近兩週'), findsOneWidget);
    expect(find.text('法人資金流向 · 買賣超金額'), findsOneWidget);
    expect(find.textContaining('法人官方買賣超金額未取得'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('研究內容尚未就緒'), 180,
      scrollable: find.byType(Scrollable).first);
    expect(find.text('研究內容尚未就緒'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Watchlist waiting is bounded and offers a retry without spinner',
      (tester) async {
    mobileView(tester);
    final api = StalledWatchlistApi();
    await tester.pumpWidget(MaterialApp(home: FinalWatchlistPage(api)));
    await tester.pump();
    expect(find.text('關注清單載入中'), findsOneWidget);
    expect(find.text('我的關注 —/50'), findsOneWidget);
    await tester.pump(const Duration(seconds: 10));
    await tester.pump();
    expect(find.text('關注清單載入中'), findsOneWidget);
    expect(find.text('關注清單暫時無法使用'), findsNothing);
    await tester.pump(const Duration(seconds: 16));
    await tester.pump();
    expect(find.text('關注清單暫時無法使用'), findsOneWidget);
    expect(find.text('我的關注 —/50'), findsOneWidget);
    expect(find.text('我的關注 0/50'), findsNothing);
    expect(find.text('重試'), findsOneWidget);
    expect(find.byType(CircularProgressIndicator), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('390px Watchlist is owner-centered and preserves off-universe row',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/me/watchlist': [
        {
          'symbol': '2330',
          'stock_name': '台積電',
          'market_price': '1000',
          'price_date': '2026-10-02',
          'price_status': 'available',
          'held': true,
          'target_price': '1100',
          'pending_note_count': 1,
          'in_market': false,
          'version': 4,
        }
      ]
    });

    await tester.pumpWidget(MaterialApp(home: FinalWatchlistPage(api)));
    await tester.pumpAndSettle();

    expect(find.text('關注'), findsOneWidget);
    expect(find.byKey(const Key('watch-add-button')), findsOneWidget);
    expect(find.text('我的關注 1/50'), findsOneWidget);
    expect(find.byKey(const Key('watchlist-card-wall')), findsOneWidget);
    expect(find.byKey(const ValueKey('watch-row-2330')), findsOneWidget);
    expect(find.text('台積電 2330'), findsOneWidget);
    expect(find.text('已退出有效名冊 · 仍保留關注'), findsOneWidget);
    expect(find.byIcon(Icons.drag_handle), findsNothing);

    await tester.tap(find.byKey(const Key('watch-view-toggle')));
    await tester.pumpAndSettle();
    expect(find.byKey(const ValueKey('watch-row-2330')), findsOneWidget);
    expect(find.text('台積電'), findsOneWidget);
    expect(find.text('2330 · C池'), findsOneWidget);
    expect(find.text('已持有'), findsOneWidget);
    expect(find.text('已退出有效名冊 · 仍保留關注'), findsOneWidget);
    expect(find.byIcon(Icons.drag_handle), findsNothing);

    await tester.ensureVisible(find.byKey(const Key('watch-add-button')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('watch-add-button')));
    await tester.pumpAndSettle();
    expect(find.text('搜尋關注股票'), findsOneWidget);
    expect(find.widgetWithText(FilledButton, '搜尋'), findsOneWidget);
    expect(find.widgetWithText(FilledButton, '儲存'), findsNothing);
    await tester.tap(find.text('取消'));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
  }, variant: TargetPlatformVariant.only(TargetPlatform.windows));

  testWidgets('390px Ledger keeps withheld valuation separate from confirmed buy-only YTD zero',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': null,
            'cost_basis': '200',
            'unrealized_pnl': null,
            'unrealized_return': null,
            'aggregate_status': 'withheld',
            'affected_symbols': ['2330'],
            'valuation_status': 'partial',
            'ledger_version': 24,
            'valuation_date': '2026-10-05'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': [
        {
          'symbol': '2330',
          'stock_name': '台積電',
          'shares': '2',
          'average_cost': '100',
          'market_price': null,
          'unrealized_pnl': null,
          'unrealized_return': null,
          'valuation_date': '2026-10-05',
          'price_status': 'missing'
        }
      ],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'pending-event',
          'ledger_version': 24,
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2026-10-01',
          'symbol': '2330',
          'shares': '2',
          'price': '100',
          'currency': 'TWD',
        }
      ],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
    });

    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(api, now: () => DateTime.utc(2026, 10, 1, 6))));
    await tester.pumpAndSettle();

    expect(find.text('持股／記帳'), findsOneWidget);
    expect(find.text('筆記'), findsNothing);
    expect(find.text('持股市值'), findsOneWidget);
    expect(find.text('本年已實現損益'), findsOneWidget);
    expect(find.text('0.0 萬元'), findsOneWidget);
    final recalc = find.byKey(const Key('recalculate-pnl'));
    await tester.scrollUntilVisible(recalc, 180,
        scrollable: find.byType(Scrollable).first);
    expect(recalc, findsOneWidget);
    expect(find.text('重新計算年度損益'), findsOneWidget);
    expect(find.text('總額暫不發布'), findsWidgets);
    expect(find.text('持股'), findsWidgets);
    expect(find.text('紀錄'), findsOneWidget);
    expect(find.text('報表'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger permits inline YTD calculation during background Mart queue',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': null,
            'cost_basis': '100',
            'unrealized_pnl': null,
            'unrealized_return': null,
            'aggregate_status': 'withheld',
            'valuation_status': 'partial',
            'ledger_version': 162,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'pending-163',
          'ledger_version': 163,
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2026-10-07',
          'symbol': '2330',
          'shares': '1',
          'price': '100',
          'currency': 'TWD',
        }
      ],
      '/api/v1/me/journal/recalculation-status': {
        'request_id': 'recalc-1',
        'requested_ledger_version': 163,
        'status': 'QUEUED',
        'trigger_source': 'manual',
        'can_retry': false,
      },
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-07T07:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: FinalLedgerPage(
          api,
          active: false,
          now: () => DateTime.utc(2026, 10, 6, 23),
        ),
      ),
    );
    await tester.pumpAndSettle();

    final recalc = find.byKey(const Key('recalculate-pnl'));
    await tester.scrollUntilVisible(recalc, 180,
        scrollable: find.byType(Scrollable).first);
    final button = tester.widget<OutlinedButton>(recalc);
    // The background Mart queue does not lock the inline annual calculation.
    expect(button.onPressed, isNotNull);
    expect(find.text('重新計算年度損益'), findsOneWidget);
    expect(find.text('完整報表同步排隊中（不影響年度損益）'), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('Ledger surfaces failed recalc reason and permits retry',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': null,
            'cost_basis': '100',
            'unrealized_pnl': null,
            'unrealized_return': null,
            'aggregate_status': 'withheld',
            'valuation_status': 'partial',
            'ledger_version': 162,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'pending-163',
          'ledger_version': 163,
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2026-10-07',
          'symbol': '2330',
          'shares': '1',
          'price': '100',
          'currency': 'TWD',
        }
      ],
      '/api/v1/me/journal/recalculation-status': {
        'request_id': 'recalc-1',
        'requested_ledger_version': 163,
        'status': 'FAILED',
        'error_code': 'ICEBERG_ERROR',
        'message': 'Private Mart 寫入失敗，已停止本次工作',
        'can_retry': true,
      },
      '/api/v1/me/journal/recalculate': {
        'status': 'SUCCEEDED',
        'mode': 'inline',
        'ledger_version': 163,
        'already_active': false,
      },
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-07T07:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FinalLedgerPage(
            api,
            active: false,
            now: () => DateTime.utc(2026, 10, 6, 23),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    final retry = find.text('重新嘗試');
    await tester.scrollUntilVisible(retry, 180,
        scrollable: find.byType(Scrollable).first);
    expect(retry, findsOneWidget);
    expect(
      find.text('重算失敗：Private Mart 寫入失敗，已停止本次工作'),
      findsOneWidget,
    );

    await tester.ensureVisible(retry);
    await tester.tap(retry);
    await tester.pumpAndSettle();
    expect(api.posts, contains('/api/v1/me/journal/recalculate'));
    expect(find.text('本年已實現損益已更新'), findsOneWidget);
    expect(tester.takeException(), isNull);

    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('Ledger keeps confirmed YTD zero on holdings while report shows allocation instead',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': '0',
            'cost_basis': '0',
            'unrealized_pnl': '0',
            'unrealized_return': '0',
            'aggregate_status': 'available',
            'valuation_status': 'available',
            'ledger_version': 0,
            'valuation_date': '2026-10-05'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': const [],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
    });

    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(api, now: () => DateTime.utc(2026, 10, 1, 6))));
    await tester.pumpAndSettle();

    expect(find.text('本年已實現損益'), findsOneWidget);
    expect(find.text('本年度確認無交易'), findsOneWidget);
    expect(find.text('待更新／尚未確認'), findsNothing);
    final recalc = find.byKey(const Key('recalculate-pnl'));
    await tester.scrollUntilVisible(recalc, 180,
        scrollable: find.byType(Scrollable).first);
    expect(recalc, findsOneWidget);

    await tester.tap(find.text('報表'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('portfolio-allocation-view')), findsOneWidget);
    expect(find.text('本年度確認無交易；已實現損益 0'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger keeps YTD unavailable on holdings while report does not claim zero',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$year': Exception('pnl unavailable'),
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': const [],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
    });

    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(api, now: () => DateTime.utc(2026, 10, 1, 6))));
    await tester.pumpAndSettle();

    expect(find.text('年度損益未確認'), findsOneWidget);
    expect(find.text('本年度確認無交易'), findsNothing);

    await tester.tap(find.text('報表'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('portfolio-allocation-view')), findsOneWidget);
    expect(find.text('本年已實現損益目前無法確認'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger uses minus signs and Taiwan red-green colors for aggregate PnL',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': '9500000',
            'cost_basis': '10000000',
            'unrealized_pnl': '-500000',
            'unrealized_return': '-0.05',
            'aggregate_status': 'available',
            'valuation_status': 'available',
            'ledger_version': 2,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': [
        {
          'currency': 'TWD',
          'realized_pnl': '-200000',
          'valuation_date': '2026-10-06',
          'ledger_version': 2,
        }
      ],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': const [],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
    });

    await tester.pumpWidget(MaterialApp(
      home: FinalLedgerPage(
        api,
        active: false,
        now: () => DateTime.utc(2026, 10, 6, 7),
      ),
    ));
    await tester.pumpAndSettle();

    expect(legacy.accountingNumber('-1234'), '-1,234');
    final unrealized = tester.widget<Text>(find.text('-50.0 萬元'));
    final realized = tester.widget<Text>(find.text('-20.0 萬元'));
    final unrealizedReturn = tester.widget<Text>(find.text('報酬 -5%'));
    expect(unrealized.style?.color, fvLoss);
    expect(realized.style?.color, fvLoss);
    expect(unrealizedReturn.style?.color, fvLoss);
    expect(find.textContaining('(50)'), findsNothing);
    expect(find.textContaining('(20)'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger Records preserves append-only correction workflow',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': '100',
            'cost_basis': '100',
            'unrealized_pnl': '0',
            'unrealized_return': '0',
            'aggregate_status': 'available',
            'valuation_status': 'available',
            'ledger_version': 1,
            'valuation_date': '2026-10-05'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': [
        {
          'currency': 'TWD',
          'realized_pnl': '0',
          'valuation_date': '2026-10-05'
        }
      ],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'event-1',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2026-10-05',
          'symbol': '2330',
          'stock_name': '台積電',
          'shares': '1',
          'price': '100',
          'fee': '0',
          'tax': '0',
          'currency': 'TWD',
          'net_cash_flow': '-100'
        }
      ],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
    });

    await tester.pumpWidget(
      MaterialApp(home: Scaffold(body: FinalLedgerPage(api, now: () => DateTime.utc(2026, 10, 1, 6)))),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('紀錄'));
    await tester.pumpAndSettle();

    expect(find.byTooltip('建立更正'), findsNothing);
    await tester.tap(find.text('$year 年 10 月'));
    await tester.pumpAndSettle();
    expect(find.byTooltip('建立更正'), findsOneWidget);
    await tester.tap(find.byTooltip('建立更正'));
    await tester.pumpAndSettle();
    expect(find.text('建立更正'), findsOneWidget);

    await tester.tap(find.text('儲存'));
    await tester.pumpAndSettle();

    expect(
      api.posts,
      contains('/api/v1/me/journal/events/event-1/corrections'),
    );
    expect(find.text(legacy.portfolioPendingMessage), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger Records deletes by append-only reversal after confirmation',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'event-delete-1',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2026-10-05',
          'symbol': '2330',
          'stock_name': '台積電',
          'shares': '1',
          'price': '100',
          'fee': '0',
          'tax': '0',
          'currency': 'TWD',
          'net_cash_flow': '-100'
        }
      ],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/journal/symbol-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-07T07:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FinalLedgerPage(
            api,
            now: () => DateTime.utc(2026, 10, 6, 23),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('紀錄'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('$year 年 10 月'));
    await tester.pumpAndSettle();

    expect(find.byTooltip('刪除交易'), findsOneWidget);
    await tester.tap(find.byTooltip('刪除交易'));
    await tester.pumpAndSettle();
    expect(find.text('刪除這筆交易？'), findsOneWidget);
    expect(find.textContaining('REVERSAL'), findsOneWidget);

    await tester.tap(find.text('確認刪除'));
    await tester.pumpAndSettle();

    expect(
      api.posts,
      contains('/api/v1/me/journal/events/event-delete-1/reversals'),
    );
    expect(find.text('交易已作廢，持股與損益重新計算中'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger Records switches annual detail between month and stock aggregates',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$year': [
        {
          'currency': 'TWD',
          'realized_pnl': '150',
          'valuation_date': '2026-10-06'
        }
      ],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'event-1',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2026-10-05',
          'symbol': '2330',
          'stock_name': '台積電',
          'shares': '10',
          'price': '100',
          'currency': 'TWD',
          'net_cash_flow': '-1000'
        }
      ],
      '/api/v1/me/journal/monthly-summary?year=$year': {
        'items': [
          {
            'month': 10,
            'currency': 'TWD',
            'purchase_outflow': '1000',
            'sale_proceeds': '600',
            'cash_dividends': '50',
            'realized_pnl': '150',
            'transaction_count': 3,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/journal/symbol-summary?year=$year': {
        'items': [
          {
            'symbol': '2330',
            'stock_name': '台積電',
            'currency': 'TWD',
            'purchase_outflow': '1000',
            'sale_proceeds': '600',
            'cash_dividends': '50',
            'realized_pnl': '150',
            'transaction_count': 3,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-06T14:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FinalLedgerPage(
            api,
            now: () => DateTime.utc(2026, 10, 1, 6),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('紀錄'));
    await tester.pumpAndSettle();

    expect(find.text('年度已實現損益 TWD 150'), findsOneWidget);
    expect(find.text('按月份'), findsOneWidget);
    expect(find.text('按個股'), findsOneWidget);
    expect(find.text('$year 年 10 月'), findsOneWidget);
    expect(find.text('已實現損益 TWD 150'), findsOneWidget);
    expect(find.textContaining('買進 · 台積電（2330）'), findsNothing);

    await tester.tap(find.text('$year 年 10 月'));
    await tester.pumpAndSettle();
    expect(find.textContaining('買進 · 台積電（2330）'), findsOneWidget);

    await tester.tap(find.text('按個股'));
    await tester.pumpAndSettle();

    expect(find.text('台積電（2330）'), findsOneWidget);
    expect(find.text('已實現損益 TWD 150'), findsOneWidget);
    expect(find.text('買進支出 TWD 1,000'), findsNothing);
    expect(find.text('交易 3 筆'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Final Ledger restores manual MIS refresh on holdings',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': const [],
      '/api/v1/me/journal/monthly-summary?year=$year': {'items': const []},
      '/api/v1/me/journal/symbol-summary?year=$year': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
      '/api/v1/me/portfolio/quotes': {
        'ledger_version': 164,
        'positions': [
          {
            'symbol': '2330',
            'stock_name': '台積電',
            'currency': 'TWD',
            'shares': '1',
            'average_cost': '100',
            'market_price': '101.35',
            'market_value': '101.35',
            'unrealized_pnl': '1.35',
            'unrealized_return': '0.0135',
            'quote_at': '2026-10-06T13:30:00+08:00',
            'valuation_date': '2026-10-05',
            'price_status': 'available',
            'valuation_kind': 'intraday'
          }
        ],
        'items': [
          {
            'currency': 'TWD',
            'market_value': '101.35',
            'unrealized_pnl': '1.35',
            'unrealized_return': '0.0135',
            'aggregate_status': 'available',
            'valuation_date': '2026-10-05'
          }
        ],
        'checked_at': '2026-10-06T14:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FinalLedgerPage(
            api,
            now: () => DateTime.utc(2026, 10, 1, 6),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('ledger v164'), findsOneWidget);
    await tester.scrollUntilVisible(find.text('更新持股股價'), 180,
        scrollable: find.byType(Scrollable).first);
    expect(find.text('更新持股股價'), findsOneWidget);
    // The status caption is lazy-built below the button on narrow screens.
    await tester.scrollUntilVisible(find.textContaining('正式／休市'), 80,
        scrollable: find.byType(Scrollable).first);
    expect(find.textContaining('正式／休市'), findsOneWidget);
    expect(
      api.reads.where((path) => path == '/api/v1/me/portfolio/quotes').length,
      1,
    );

    await tester.tap(find.text('更新持股股價'));
    await tester.pumpAndSettle();

    expect(
      api.posts.where((path) => path == '/api/v1/me/portfolio/quotes/refresh').length,
      1,
    );
    await tester.scrollUntilVisible(find.byKey(const Key('holding-latest-price-2330')),
      160, scrollable: find.byType(Scrollable).first);
    expect(find.text('成本 100.00'), findsOneWidget);
    expect(find.byKey(const Key('holding-latest-price-2330')), findsOneWidget);
    expect(find.byKey(const Key('holding-pnl-2330')), findsOneWidget);
    expect(find.byKey(const Key('holding-return-2330')), findsOneWidget);
    final holdingPnl =
        tester.widget<Text>(find.byKey(const Key('holding-pnl-2330')));
    final holdingReturn =
        tester.widget<Text>(find.byKey(const Key('holding-return-2330')));
    expect(holdingPnl.style?.color, fvDarkGain);
    expect(holdingReturn.style?.color, fvDarkGain);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger after 14:30 reads latest price once across tab re-entry',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': const [],
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-06T15:00:00+08:00',
        'market_open': false,
        'session': 'closed',
      },
    });
    var active = true;
    late StateSetter updateHost;

    await tester.pumpWidget(MaterialApp(
      home: StatefulBuilder(builder: (context, setState) {
        updateHost = setState;
        return FinalLedgerPage(
          api,
          active: active,
          now: () => DateTime.utc(2026, 10, 6, 7),
        );
      }),
    ));
    await tester.pumpAndSettle();
    expect(
      api.reads.where((path) => path == '/api/v1/me/portfolio/quotes').length,
      1,
    );

    updateHost(() => active = false);
    await tester.pump();
    updateHost(() => active = true);
    await tester.pumpAndSettle();

    expect(
      api.reads.where((path) => path == '/api/v1/me/portfolio/quotes').length,
      1,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger year selector reveals cleared 2025 KGI fund trades by stock',
      (tester) async {
    mobileView(tester);
    final currentYear = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$currentYear': const [],
      '/api/v1/me/journal/history?year=$currentYear': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/monthly-summary?year=$currentYear': {'items': const []},
      '/api/v1/me/journal/symbol-summary?year=$currentYear': {'items': const []},
      '/api/v1/me/portfolio/performance?year=$currentYear': {'items': const []},
      '/api/v1/me/notes': const [],
      '/api/v1/me/journal/history?year=2025': [
        {
          'event_id': 'kgi-buy-1',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2025-09-11',
          'symbol': '2883',
          'stock_name': '凱基金',
          'shares': '20000',
          'price': '15.05',
          'currency': 'TWD',
          'net_cash_flow': '-301171'
        },
        {
          'event_id': 'kgi-buy-2',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'BUY',
          'trade_date': '2025-09-24',
          'symbol': '2883',
          'stock_name': '凱基金',
          'shares': '30000',
          'price': '15.05',
          'currency': 'TWD',
          'net_cash_flow': '-451757'
        },
        {
          'event_id': 'kgi-sell',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'SELL',
          'trade_date': '2025-10-22',
          'symbol': '2883',
          'stock_name': '凱基金',
          'shares': '50000',
          'price': '16.1',
          'currency': 'TWD',
          'net_cash_flow': '802127'
        }
      ],
      '/api/v1/me/journal/monthly-summary?year=2025': {
        'items': [
          {
            'month': 9,
            'currency': 'TWD',
            'purchase_outflow': '752928',
            'sale_proceeds': '0',
            'cash_dividends': '0',
            'realized_pnl': '0',
            'transaction_count': 2,
            'valuation_date': '2026-10-06'
          },
          {
            'month': 10,
            'currency': 'TWD',
            'purchase_outflow': '0',
            'sale_proceeds': '802127',
            'cash_dividends': '0',
            'realized_pnl': '49199',
            'transaction_count': 1,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/journal/symbol-summary?year=2025': {
        'items': [
          {
            'symbol': '2883',
            'stock_name': '凱基金',
            'currency': 'TWD',
            'purchase_outflow': '752928',
            'sale_proceeds': '802127',
            'cash_dividends': '0',
            'realized_pnl': '49199',
            'transaction_count': 3,
            'valuation_date': '2026-10-06'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=2025': [
        {
          'currency': 'TWD',
          'realized_pnl': '49199',
          'valuation_date': '2026-10-06'
        }
      ],
      '/api/v1/me/portfolio/performance?year=2025': {'items': const []},
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-06T14:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FinalLedgerPage(
            api,
            now: () => DateTime.utc(2026, 10, 1, 6),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('紀錄'));
    await tester.pumpAndSettle();

    await tester.tap(find.text('年度：$currentYear'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('2025 年').last);
    await tester.pumpAndSettle();

    expect(
      api.reads,
      contains('/api/v1/me/journal/records?year=2025'),
    );
    expect(find.text('2025 年 10 月'), findsOneWidget);

    await tester.tap(find.text('按個股'));
    await tester.pumpAndSettle();

    expect(find.text('年度已實現損益 TWD 49,199'), findsOneWidget);
    expect(find.text('凱基金（2883）'), findsOneWidget);
    expect(find.text('已實現損益 TWD 49,199'), findsOneWidget);
    expect(find.text('交易 3 筆'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger reports shows owner value allocation instead of retired monthly PnL',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {
        'items': [
          {
            'currency': 'TWD',
            'market_value': '300',
            'cost_basis': '250',
            'unrealized_pnl': '50',
            'unrealized_return': '0.2',
            'aggregate_status': 'available',
            'valuation_status': 'available',
            'ledger_version': 3,
            'valuation_date': '2026-10-05'
          }
        ]
      },
      '/api/v1/me/journal/pnl?year=$year': [
        {
          'currency': 'TWD',
          'realized_pnl': '80',
          'valuation_date': '2026-10-05'
        }
      ],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': [
        {
          'event_id': 'event-2',
          'record_version': 1,
          'event_action': 'ORIGINAL',
          'event_type': 'SELL',
          'trade_date': '2026-10-01',
          'symbol': '2330',
          'currency': 'TWD'
        }
      ],
      '/api/v1/me/journal/monthly-summary?year=$year': {
        'items': [
          {'month': 9, 'realized_pnl': '100', 'valuation_date': '2026-09-30'},
          {'month': 10, 'realized_pnl': '-20', 'valuation_date': '2026-10-05'}
        ]
      },
      '/api/v1/me/portfolio/performance?year=$year': {'items': const []},
      '/api/v1/me/notes': const [],
    });

    await tester.pumpWidget(
      MaterialApp(home: Scaffold(body: FinalLedgerPage(api, now: () => DateTime.utc(2026, 10, 1, 6)))),
    );
    await tester.pumpAndSettle();
    await tester.tap(find.text('報表'));
    await tester.pumpAndSettle();

    expect(find.text('持股市值占比'), findsOneWidget);
    expect(find.byKey(const Key('portfolio-allocation-view')), findsOneWidget);
    expect(find.byKey(const Key('fv-monthly-pnl-chart')), findsNothing);
    expect(tester.takeException(), isNull);
  });


  testWidgets('Stock chart preserves published null gaps and repaints changed middle values',
      (tester) async {
    List<dynamic> series(String middle) => [
      {'date': '2026-10-01', 'value': '10'},
      {'date': '2026-10-02', 'value': null},
      {'date': '2026-10-03', 'value': middle},
      {'date': '2026-10-06', 'value': '30'},
    ];
    Widget page(String value) => MaterialApp(home: Scaffold(
      body: FvVisualSeriesChart(rows: series(value), label: '本益比', unit: 'times')));
    await tester.pumpWidget(page('20'));
    expect(find.text('部分日期缺值，圖線不跨越缺口'), findsOneWidget);
    final first = tester.widget<CustomPaint>(
        find.byKey(const Key('fv-visual-series-chart'))).painter!;
    await tester.pumpWidget(page('25'));
    final second = tester.widget<CustomPaint>(
        find.byKey(const Key('fv-visual-series-chart'))).painter!;
    expect(second.shouldRepaint(first), isTrue);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Stock A-B-A navigation ignores the original slow A response',
      (tester) async {
    final api = DelayedStockHeaderApi({
      '/api/v1/public/stock-header/2330': {
        'stock_name': '台積電', 'close': '333', 'trade_date': '2026-10-08'
      },
      '/api/v1/public/stock-header/2317': {
        'stock_name': '鴻海', 'close': '200', 'trade_date': '2026-10-08'
      },
    });
    Future<void> show(String symbol) => tester.pumpWidget(
        MaterialApp(home: FinalStockDetailPage(api: api, symbol: symbol)));
    await show('2330');
    await tester.pump();
    await show('2317');
    await tester.pump();
    expect(find.text('200.00'), findsOneWidget);
    await show('2330');
    await tester.pump();
    expect(find.text('333.00'), findsOneWidget);

    api.firstHeader.complete({
      'stock_name': '過期資料', 'close': '111', 'trade_date': '2026-09-01'
    });
    await tester.pumpAndSettle();
    expect(find.text('333.00'), findsOneWidget);
    expect(find.text('111.00'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Stock valuation refuses a chart with one usable point and a null date',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/stock-header/2330': {
        'stock_name': '台積電', 'close': '1000', 'trade_date': '2026-10-08'
      },
      '/api/v1/public/stocks/2330/visual-series?metric=pe&limit=120': {
        'metric': 'pe', 'unit': 'times', 'data_status': 'partial',
        'usable_points': 1, 'missing_reason': 'insufficient_or_invalid_points',
        'points': [
          {'date': '2026-10-07', 'value': null},
          {'date': '2026-10-08', 'value': '22'}
        ]
      },
    });
    await tester.pumpWidget(MaterialApp(home: FinalStockDetailPage(api: api, symbol: '2330')));
    await tester.pumpAndSettle();
    await stockSection(tester, 'chips_valuation');
    await tester.ensureVisible(find.byKey(const Key('chipsval-valuation')));
    await tester.tap(find.byKey(const Key('chipsval-valuation')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.byKey(const Key('visual-tab-pe')),
      250, scrollable: stockScroll);
    await tester.tap(find.byKey(const Key('visual-tab-pe')));
    await tester.pumpAndSettle();
    expect(find.textContaining('歷史資料不足'), findsOneWidget);
    expect(find.byKey(const Key('fv-visual-series-chart')), findsNothing);
    expect(find.byKey(const Key('valuation-chart-expand')), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Stock current-year EPS shows one verified quarter without fake TTM',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/stock-header/2330': {
        'stock_name': '台積電', 'close': '1000', 'trade_date': '2026-10-08'
      },
      '/api/v1/public/stocks/2330/visual-series?metric=eps&limit=120': {
        'metric': 'eps', 'unit': 'TWD_per_share', 'data_status': 'partial',
        'usable_points': 1, 'data_as_of': '2026-03-31', 'source_ids': ['mops'],
        'eps_current_year': {'year': 2026, 'required_quarters': [1, 2],
                             'available_quarters': [1], 'status': 'partial'},
        'points': [{'date': '2026-03-31', 'value': '0.35', 'source_id': 'mops'}],
      },
    });
    await tester.pumpWidget(MaterialApp(
      home: FinalStockDetailPage(api: api, symbol: '2330')));
    await tester.pumpAndSettle();
    await stockSection(tester, 'financials');
    await tester.ensureVisible(find.byKey(const Key('visual-tab-eps')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('visual-tab-eps')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.textContaining('已發布單季 EPS'), 120,
      scrollable: stockScroll);
    expect(find.textContaining('已發布單季 EPS'), findsOneWidget);
    expect(find.textContaining('0.35 元／股'), findsOneWidget);
    expect(find.textContaining('不推算四季 EPS／TTM'), findsOneWidget);
    expect(find.byKey(const Key('fv-visual-series-chart')), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Stock page omits announcements and notes without fetching them', (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({});
    await tester.pumpWidget(MaterialApp(home: FinalStockDetailPage(api: api, symbol: '2330')));
    await tester.pumpAndSettle();
    await stockSection(tester, 'profile');
    expect(find.text('筆記與待追蹤'), findsNothing);
    expect(find.text('公司公告，看懂發生什麼事'), findsNothing);
    expect(api.reads.where((p) => p.contains('/notes?') || p.contains('/events/')), isEmpty);
    expect(api.posts, isEmpty);
  });

  testWidgets('Stock valuation charts use only requested published series', (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/stock-header/2330': {
        'stock_name': '台積電', 'close': '1000', 'trade_date': '2026-10-08'
      },
      '/api/v1/public/stocks/2330/visual-series?metric=pe&limit=120': {
        'metric': 'pe', 'unit': 'times', 'data_status': 'available',
        'data_as_of': '2026-10-08', 'source_ids': ['twse'],
        'points': [
          {'date': '2026-10-07', 'value': '43.57'},
          {'date': '2026-10-08', 'value': '42.76'}
        ]
      },
    });
    await tester.pumpWidget(MaterialApp(home: FinalStockDetailPage(api: api, symbol: '2330')));
    await tester.pumpAndSettle();
    expect(api.reads.where((x) => x.contains('visual-series')), isEmpty);
    await stockSection(tester, 'financials');
    expect(api.reads.where((x) => x.contains('metric=revenue')).length, 1);
    expect(find.textContaining('歷史資料不足'), findsOneWidget);
    await stockSection(tester, 'chips_valuation');
    await tester.ensureVisible(find.byKey(const Key('chipsval-valuation')));
    await tester.tap(find.byKey(const Key('chipsval-valuation')));
    await tester.pumpAndSettle();
    await tester.scrollUntilVisible(find.byKey(const Key('visual-tab-pe')),
      250, scrollable: stockScroll);
    await tester.tap(find.byKey(const Key('visual-tab-pe')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('fv-visual-series-chart')), findsOneWidget);
    expect(find.text('來源：twse'), findsOneWidget);
    expect(api.reads.where((x) => x.contains('metric=pe')).length, 1);
    await stockSection(tester, 'financials');
    expect(api.reads.where((x) => x.contains('metric=revenue')).length, 1);
    await stockSection(tester, 'chips_valuation');
    await tester.ensureVisible(find.byKey(const Key('chipsval-valuation')));
    await tester.tap(find.byKey(const Key('chipsval-valuation')));
    await tester.pumpAndSettle();
    expect(api.reads.where((x) => x.contains('metric=pe')).length, 1);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Stock holdings wait for DB snapshot without false empty or slow fallback',
      (tester) async {
    mobileView(tester);
    final snapshot = Completer<dynamic>();
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/snapshot': snapshot.future,
      '/api/v1/me/portfolio/quotes': Exception('slow legacy quotes'),
      '/api/v1/me/journal/positions': Exception('slow legacy positions'),
    });
    await tester.pumpWidget(MaterialApp(
      home: FinalStockDetailPage(api: api, symbol: '2330')));
    await tester.pump();
    expect(find.text('持股資料載入中'), findsOneWidget);
    expect(find.text('目前無持股'), findsNothing);
    snapshot.complete({'positions': [{
      'symbol': '2330', 'shares': '2', 'average_cost': '100',
      'market_price': '125', 'unrealized_pnl': '50', 'unrealized_return': '0.25',
    }]});
    await tester.pumpAndSettle();
    expect(find.text('持有 2 股'), findsOneWidget);
    expect(find.text('未實現損益 50 · 25%'), findsOneWidget);
    expect(find.text('持股資料尚未取得'), findsNothing);
    expect(api.reads, isNot(contains('/api/v1/me/portfolio/quotes')));
    expect(api.reads, isNot(contains('/api/v1/me/journal/positions')));
  });

  for (final status in const ['available', 'stale', 'missing']) {
    testWidgets('Stock quote $status stays independent of research status',
        (tester) async {
      mobileView(tester);
      final api = FinalFakeApi({
        '/api/v1/public/stock-header/2330': {
          'stock_name': '台積電', 'close': status == 'missing' ? null : '125',
          'price_status': status, 'trade_date': '2026-10-16',
        },
        '/api/v1/public/stock-health/2330': {
          'data_status': 'waiting', 'analysis_as_of': '—',
        },
        '/api/v1/me/portfolio/snapshot': {'positions': [{
          'symbol': '2330', 'shares': '2', 'average_cost': '100',
          'market_price': '125', 'price_date': '2026-10-16',
          'unrealized_pnl': '50', 'unrealized_return': '0.25',
        }]},
      });
      await tester.pumpWidget(MaterialApp(
        home: FinalStockDetailPage(api: api, symbol: '2330')));
      await tester.pumpAndSettle();
      expect(
        find.text(legacy.uiLabel(status)),
        status == 'available' ? findsNothing : findsOneWidget,
      );
      expect(find.text('資料日 —'), findsNothing);
      expect(find.text('估值日 — · 行情日 2026-10-16'), findsNothing);
      expect(find.text('報價估值 · 行情日 2026-10-16'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('Stock Detail shows a primary chart, cached period change and zoom',
      (tester) async {
    mobileView(tester);
    final api = FinalFakeApi({
      '/api/v1/public/stock-health/2330': {
        'analysis_as_of': '2026-10-02',
        'data_status': 'available',
        'data': {
          'stock_name': '台積電',
          'mart_health_score': 82,
          'summary': '正式摘要',
          'supports': ['基本面可用'],
          'risks': ['估值風險'],
          'dimensions': {'fundamental': 80, 'valuation': 70},
        }
      },
      '/api/v1/public/stock-header/2330': {
        'stock_name': '台積電',
        'close': '125',
        'trade_date': '2026-10-03',
        'previous_close': '120',
        'change': '5',
        'change_percent': '0.0416666667',
      },
      '/api/v1/me/journal/positions': [
        {
          'symbol': '2330',
          'shares': '2',
          'average_cost': '100',
          'market_price': '120',
          'unrealized_pnl': '40',
          'unrealized_return': '0.2',
          'valuation_date': '2026-10-02',
          'price_date': '2026-10-02'
        }
      ],
      '/api/v1/me/portfolio/quotes': {
        'positions': [
          {
            'symbol': '2330',
            'shares': '2',
            'average_cost': '100',
            'market_price': '125',
            'unrealized_pnl': '50',
            'unrealized_return': '0.25',
            'valuation_date': '2026-10-03',
            'price_date': '2026-10-03',
            'price_status': 'available'
          }
        ],
        'items': const [],
        'market_open': false
      },
      '/api/v1/me/notes?symbol=2330': [
        {'body': '追蹤先進製程', 'needs_follow_up': true}
      ],
      '/api/v1/public/events/2330': [
        {'title': '法說會', 'event_date': '2026-10-10'}
      ],
      '/api/v1/public/kline/2330': [
        {
          'trade_date': '2026-10-02',
          'open': '100',
          'high': '121',
          'low': '99',
          'close': '120',
          'volume_shares': 100000
        },
        {
          'trade_date': '2026-10-03',
          'open': '120',
          'high': '123',
          'low': '116',
          'close': '118',
          'volume_shares': 120000
        }
      ],
    });

    await tester.pumpWidget(
      MaterialApp(home: FinalStockDetailPage(api: api, symbol: '2330')),
    );
    await tester.pumpAndSettle();

    expect(find.text('125.00'), findsOneWidget);
    expect(find.text('正式收盤價 · 行情日 2026-10-03'), findsOneWidget);
    expect(find.text('▲ +5.00 (+4.17%)'), findsOneWidget);
    final priceChange = tester.widget<Text>(find.byKey(const Key('stock-price-change')));
    expect(priceChange.style?.color, fvGain);
    expect(find.textContaining('我的持股'), findsOneWidget);
    expect(find.textContaining('平均成本 100.00 · 現價 125.00'), findsOneWidget);
    expect(find.text('未實現損益 50 · 25%'), findsOneWidget);
    final unrealized = tester.widget<Text>(find.byKey(const Key('stock-unrealized-pnl')));
    expect(unrealized.style?.color, fvGain);
    await stockSection(tester, 'kline');
    expect(api.reads.where((path) => path == '/api/v1/public/kline/2330').length, 1);
    await tester.scrollUntilVisible(
      find.byKey(const Key('stock-chart-expand')),
      170,
      scrollable: stockScroll,
    );
    await tester.scrollUntilVisible(find.byKey(const Key('fv-clean-kline-chart')), 120,
      scrollable: stockScroll);
    expect(find.byKey(const Key('fv-clean-kline-chart')), findsOneWidget);
    await tester.scrollUntilVisible(find.byKey(const Key('stock-window-60')), -100,
      scrollable: stockScroll);
    await Scrollable.ensureVisible(tester.element(find.byKey(const Key('stock-window-60'))), alignment: 0.5);
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('stock-window-60')));
    expect(find.byKey(const Key('stock-window-240')), findsOneWidget);
    await tester.pumpAndSettle();
    expect(api.reads.where((path) => path == '/api/v1/public/kline/2330').length, 1);
    await tester.tap(find.byKey(const Key('stock-chart-expand')));
    await tester.pumpAndSettle();
    expect(find.textContaining('捏合縮放圖表'), findsOneWidget);
    await tester.tap(find.byTooltip('關閉圖表'));
    await tester.pumpAndSettle();

    expect(find.byKey(const Key('fv-health-bars')), findsNothing);

    await stockSection(tester, 'profile');
    expect(find.byKey(const Key('stock-profile-table-view')), findsOneWidget);
    expect(
      api.reads.where((path) => path == '/api/v1/public/kline/2330').length,
      1,
    );
    expect(find.text('K 線／OHLCV'), findsNothing);
    expect(tester.takeException(), isNull);
  });
  testWidgets('Stock chart first timeout retries typed rows without losing quote',
      (tester) async {
    mobileView(tester);
    final messages = <String>[];
    final originalPrint = debugPrint;
    debugPrint = (String? message, {int? wrapWidth}) {
      if (message != null) messages.add(message);
    };
    addTearDown(() => debugPrint = originalPrint);
    final firstChart = Completer<dynamic>();
    const path = '/api/v1/public/kline/2330';
    final api = FinalFakeApi({
      '/api/v1/public/stock-header/2330': {
        'symbol': '2330', 'name': '台積電', 'close': '125',
        'trade_date': '2026-10-16', 'price_status': 'available',
      },
      '/api/v1/me/portfolio/snapshot': {'positions': const []},
      path: firstChart.future,
    });
    await tester.pumpWidget(
      MaterialApp(home: FinalStockDetailPage(api: api, symbol: '2330')),
    );
    await tester.pump();
    expect(find.text('125.00'), findsOneWidget);
    await tester.tap(find.byKey(const Key('stock-section-kline')));
    await tester.pump();
    await tester.scrollUntilVisible(find.text('價格圖載入中；其餘個股資訊可先查看'), 120,
      scrollable: stockScroll);
    expect(find.text('價格圖載入中；其餘個股資訊可先查看'), findsOneWidget);
    await tester.pump(const Duration(seconds: 10));
    await tester.pumpAndSettle();
    expect(find.text('價格圖暫時無法使用'), findsOneWidget);
    expect(messages.single, contains('stock_chart_read_failed symbol=2330 kind=timeout'));
    expect(messages.single, isNot(contains('Bearer')));
    debugPrint = originalPrint;
    await tester.scrollUntilVisible(find.text('125.00'), -200,
      scrollable: stockScroll);
    expect(find.text('125.00'), findsOneWidget);
    api.values[path] = {'rows': [
      {'trade_date': '2026-10-15', 'open': '120', 'high': '126',
       'low': '119', 'close': '123', 'volume_shares': 1000},
      {'trade_date': '2026-10-16', 'open': '123', 'high': '126',
       'low': '122', 'close': '125', 'volume_shares': 2000},
    ]};
    await tester.scrollUntilVisible(find.text('重試'), 120,
      scrollable: stockScroll);
    await tester.ensureVisible(find.text('重試'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('重試'));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('fv-clean-kline-chart')), findsOneWidget);
    expect(find.text('價格圖暫時無法使用'), findsNothing);
    expect(api.reads.where((value) => value == path).length, 2);
    firstChart.complete({'rows': const []});
    await tester.pump();
    expect(find.byKey(const Key('fv-clean-kline-chart')), findsOneWidget);
    await tester.scrollUntilVisible(find.text('125.00'), -200,
      scrollable: stockScroll);
    expect(find.text('125.00'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Ledger initial holdings defers inactive section requests',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = FinalFakeApi({
      '/api/v1/me/portfolio/summary': {'items': const []},
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/positions': const [],
      '/api/v1/me/journal/history?year=$year': const [],
      '/api/v1/me/portfolio/quotes': {
        'positions': const [],
        'items': const [],
        'checked_at': '2026-10-06T14:00:00+08:00',
        'market_open': false,
      },
    });

    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: FinalLedgerPage(
            api,
            now: () => DateTime.utc(2026, 10, 1, 6),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    // Cash first-use action takes some of the phone's above-the-fold space.
    expect(find.byKey(const Key('ledger-cash-edit')), findsOneWidget);
    expect(
      api.reads,
      isNot(contains('/api/v1/me/journal/monthly-summary?year=$year')),
    );
    expect(api.reads, isNot(contains('/api/v1/me/journal/history?year=$year')));
    expect(api.reads, isNot(contains('/api/v1/me/journal/records?year=$year')));
    expect(
      api.reads,
      isNot(contains('/api/v1/me/journal/symbol-summary?year=$year')),
    );
    expect(
      api.reads,
      isNot(contains('/api/v1/me/portfolio/performance?year=$year')),
    );
    expect(api.reads, isNot(contains('/api/v1/me/notes')));

    await tester.tap(find.text('紀錄'));
    await tester.pumpAndSettle();

    expect(
      api.reads,
      contains('/api/v1/me/journal/records?year=$year'),
    );
    expect(api.reads.where((path) => path == '/api/v1/me/journal/records?year=$year').length, 1);
    expect(api.reads, isNot(contains('/api/v1/me/journal/history?year=$year')));
    expect(
      api.reads,
      isNot(contains('/api/v1/me/journal/symbol-summary?year=$year')),
    );
    expect(
      api.reads,
      isNot(contains('/api/v1/me/portfolio/performance?year=$year')),
    );
    expect(api.reads, isNot(contains('/api/v1/me/notes')));
    expect(find.text('筆記'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('holdings paints before slow history, shows official daily move, and hides four metrics off holdings',
      (tester) async {
    mobileView(tester);
    final year = DateTime.now().year;
    final api = DeferredLedgerApi({
      '/api/v1/me/portfolio/summary': {
        'items': [{
          'currency': 'TWD', 'market_value': '1622500',
          'unrealized_pnl': '-65000', 'unrealized_return': '-0.0385',
          'aggregate_status': 'available', 'valuation_date': '2026-10-08',
        }]
      },
      '/api/v1/me/journal/positions': [{
        'symbol': '2382', 'stock_name': '廣達', 'shares': '5000',
        'currency': 'TWD', 'average_cost': '337.5', 'market_price': '324.5',
        'unrealized_pnl': '-65000', 'unrealized_return': '-0.0385',
        'price_status': 'available',
      }],
      '/api/v1/me/journal/pnl?year=$year': const [],
      '/api/v1/me/journal/recalculation-status': {'status': 'IDLE'},
      '/api/v1/me/portfolio/quotes': {
        'positions': [{
          'symbol': '2382', 'stock_name': '廣達', 'shares': '5000',
          'currency': 'TWD', 'average_cost': '337.5',
          'market_price': '324.5', 'unrealized_pnl': '-65000',
          'unrealized_return': '-0.0385', 'price_status': 'available',
          'change': '-10.5', 'change_percent': '-0.03134328358',
          'day_change_amount': '-52500', 'previous_close': '335',
          'previous_close_date': '2026-10-07',
          'price_date': '2026-10-08', 'price_source': 'core_ohlcv',
        }],
        'items': [{
          'currency': 'TWD', 'market_value': '1622500',
          'unrealized_pnl': '-65000', 'unrealized_return': '-0.0385',
          'aggregate_status': 'available', 'valuation_date': '2026-10-08',
        }],
        'checked_at': '2026-10-08T14:40:00+08:00',
        'market_open': false, 'session': 'closed',
      },
    });
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
        api, now: () => DateTime.utc(2026, 10, 8, 7))));
    await tester.pumpAndSettle();
    expect(api.history.isCompleted, false);
    expect(find.text('持股市值'), findsOneWidget);
    final dayFinder = find.byKey(const Key('holding-day-amount-2382'));
    await tester.scrollUntilVisible(dayFinder, 180,
        scrollable: find.byType(Scrollable).first);
    final day = tester.widget<Text>(dayFinder);
    expect(day.data, '-52,500');
    final price = tester.widget<Text>(find.byKey(const Key('holding-latest-price-2382')));
    expect(price.style?.color, fvDarkLoss);
    final navigationY = tester.getTopLeft(find.byType(SegmentedButton<int>)).dy;
    await tester.drag(find.byKey(const Key('final-ledger-scroll')), const Offset(0, -300));
    await tester.pumpAndSettle();
    expect(tester.getTopLeft(find.byType(SegmentedButton<int>)).dy, navigationY);
    await tester.tap(find.text('紀錄'));
    await tester.pump();
    expect(find.text('持股市值'), findsNothing);
    await tester.tap(find.text('報表'));
    await tester.pump();
    expect(find.text('持股市值'), findsNothing);
    expect(find.text('筆記'), findsNothing);
    expect(tester.takeException(), isNull);
    // Release the intentionally blocked history Future to cancel its timeout
    // timer before the widget test finishes; normal UI must not await it.
    api.history.complete(const <dynamic>[]);
    await tester.pump();
    await tester.pumpWidget(const SizedBox.shrink());
    await tester.pump();
  });

  testWidgets('FvKlineChart renders KD indicator correctly when showKd is true', (tester) async {
    final klineRows = [
      for (var i = 1; i <= 20; i++)
        {
          'trade_date': '2026-10-${i.toString().padLeft(2, '0')}',
          'open': (100 + i).toString(),
          'high': (105 + i).toString(),
          'low': (98 + i).toString(),
          'close': (102 + i).toString(),
          'volume_shares': '1000000',
        }
    ];
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: FvKlineChart(rows: klineRows, maxPoints: 20, showKd: true),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('fv-kline-chart')), findsOneWidget);
    expect(find.text('K(9,3)'), findsOneWidget);
    expect(find.text('D(9,3)'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('FvPeRiverChart renders valuation river bands and responds to touch', (tester) async {
    final epsRows = [
      {'date': '2023-09-30', 'value': '2.0'},
      {'date': '2023-12-31', 'value': '2.5'},
      {'date': '2024-03-31', 'value': '1.5'},
      {'date': '2024-06-30', 'value': '2.0'},
      {'date': '2024-09-30', 'value': '2.2'},
    ];
    final klineRows = [
      for (var i = 1; i <= 30; i++)
        {
          'trade_date': '2024-08-${i.toString().padLeft(2, '0')}',
          'close': (150 + i).toString(),
        }
    ];
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: FvPeRiverChart(klineRows: klineRows, epsRows: epsRows),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('fv-pe-river-chart')), findsOneWidget);
    expect(find.textContaining('本益比估值河流圖'), findsOneWidget);
    expect(find.text('收盤價'), findsOneWidget);
    await tester.tap(find.byKey(const Key('fv-pe-river-chart')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });

  testWidgets('FvPbRiverChart and FvYieldRiverChart render smooth valuation rivers',
      (tester) async {
    final klineRows = [
      for (var i = 0; i < 60; i++)
        {
          'trade_date': DateTime(2026, 7, 1).add(Duration(days: i)).toIso8601String().substring(0, 10),
          'close': (100 + (i % 15) * 1.5).toStringAsFixed(2),
        }
    ];
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SingleChildScrollView(
          child: Column(
            children: [
              FvPbRiverChart(
                klineRows: klineRows,
                financialRatios: {
                  'latest': {'period': '2026Q3'},
                  'quarters': [
                    {'period': '2026Q1', 'book_value_per_share': 48.0},
                    {'period': '2026Q2', 'book_value_per_share': 50.0},
                    {'period': '2026Q3', 'book_value_per_share': 52.5},
                  ],
                },
              ),
              FvYieldRiverChart(
                klineRows: klineRows,
                dividends: {
                  'as_of_date': '2026-08-30',
                  'history': [
                    {'ex_date': '2024-07-10', 'cash_dividend_per_share': 4.5},
                    {'ex_date': '2025-07-10', 'cash_dividend_per_share': 5.0},
                    {'ex_date': '2026-07-10', 'cash_dividend_per_share': 5.5},
                  ],
                },
              ),
            ],
          ),
        ),
      ),
    ));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('fv-pb-river-chart')), findsOneWidget);
    expect(find.textContaining('股價淨值比河流圖'), findsOneWidget);
    expect(find.byKey(const Key('fv-yield-river-chart')), findsOneWidget);
    expect(find.textContaining('殖利率河流圖'), findsOneWidget);
    await tester.tap(find.byKey(const Key('fv-pb-river-chart')));
    await tester.pumpAndSettle();
    await tester.ensureVisible(find.byKey(const Key('fv-yield-river-chart')));
    await tester.pumpAndSettle();
    await tester.tap(find.byKey(const Key('fv-yield-river-chart')));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
  });
}
