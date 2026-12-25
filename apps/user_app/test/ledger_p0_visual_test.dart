import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:janus_user_app/final_visual_pages.dart';
import 'package:janus_user_app/final_visual_common.dart';
import 'package:janus_user_app/final_stock_detail.dart';
import 'package:janus_user_app/main.dart' as legacy;

class HoldingsP0Api extends legacy.Api {
  HoldingsP0Api(this.snapshot) : super('test');
  final Map<String, dynamic> snapshot;
  final reads = <String>[];
  final posts = <String>[];
  String queueStatus = 'IDLE';

  @override
  Future<dynamic> post(String path, Map<String, dynamic> body) async {
    posts.add(path);
    if (path == '/api/v1/me/journal/recalculate') {
      queueStatus = 'SUCCEEDED';
      return {'status': 'SUCCEEDED', 'already_active': false};
    }
    return body;
  }


  @override
  Future<dynamic> get(String path) async {
    reads.add(path);
    if (path == '/api/v1/me/portfolio/snapshot' ||
        path == '/api/v1/me/portfolio/quotes') return snapshot;
    if (path == '/api/v1/me/journal/recalculation-status') {
      return {'status': queueStatus, 'can_retry': true};
    }
    return const <dynamic>[];
  }
}

Map<String,dynamic> _snapshot({bool missing = false}) => {
  'ledger_version': 5,
  'session': 'closed',
  'positions': [
    {
      'symbol': '00719B', 'currency': 'TWD', 'shares': '30000',
      'average_cost': '31.16', 'price_status': missing ? 'missing' : 'available',
      'market_price': missing ? null : '31.12',
      'unrealized_pnl': missing ? null : '-1200',
      'unrealized_return': missing ? null : '-0.001283697',
      'change': missing ? null : '0.10',
      'change_percent': missing ? null : '0.00322',
      'day_change_amount': missing ? null : '3000',
      'previous_close': missing ? null : '31.02',
      'previous_close_date': missing ? null : '2026-10-08',
      'price_date': missing ? null : '2026-10-12',
      'price_source': missing ? null : 'tpex_openapi_eod',
      'missing_reason': missing ? 'latest_price_missing' : null,
    }
  ],
  'items': [
    {
      'currency': 'TWD', 'ledger_version': 5,
      'market_value': missing ? null : '933600',
      'unrealized_pnl': missing ? null : '-1200',
      'unrealized_return': missing ? null : '-0.001283697',
      'aggregate_status': missing ? 'withheld' : 'available',
      'day_change_amount': missing ? null : '3000',
      'day_change_status': missing ? 'incomplete' : 'available',
      'day_priced_symbol_count': missing ? 0 : 1,
      'day_unpriced_symbols': missing ? ['00719B'] : [],
      'day_change_date': missing ? null : '2026-10-12',
      'valuation_status': missing ? 'partial' : 'available',
      'valuation_date': '2026-10-12',
      'affected_symbols': missing ? ['00719B'] : [],
    }
  ]
};

void _phone(WidgetTester tester) {
  tester.view.physicalSize = const Size(390,844);
  tester.view.devicePixelRatio = 1;
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
}

void main() {
  testWidgets('Holdings limits color the price only', (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    (snapshot['positions'] as List).add({
      'symbol': '2327', 'stock_name': '國巨', 'currency': 'TWD',
      'instrument_kind': 'EQUITY', 'shares': '4000',
      'average_cost': '582.61', 'market_price': '411.00',
      'price_status': 'available', 'quote_state': 'intraday',
      'previous_close': '374', 'previous_close_source': 'shioaji_previous_close',
      'change': '37.00', 'change_percent': '0.0989',
      'day_change_amount': '148000', 'unrealized_pnl': '-686438',
      'unrealized_return': '-0.29',
    });
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), now: () => DateTime.utc(2026, 11, 9, 2))));
    await tester.pumpAndSettle();
    final price = find.byKey(const Key('holding-latest-price-2327'));
    await tester.scrollUntilVisible(price, 160,
        scrollable: find.byType(Scrollable).first);
    final ancestor = find.ancestor(of: price, matching: find.byType(Container));
    expect(tester.widgetList<Container>(ancestor).any((container) =>
        (container.decoration is BoxDecoration) &&
        (container.decoration! as BoxDecoration).color == fvLimitUpFill), isTrue);
    expect(find.text('411.00'), findsOneWidget);
    expect(find.text('-686,438'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Phone Ledger has one Hero, cumulative upper and daily lower',
      (tester) async {
    _phone(tester);
    final api = HoldingsP0Api(_snapshot());
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(api,
      now: () => DateTime.utc(2026,10,12,7))));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ledger-market-value-hero')), findsOneWidget);
    expect(find.byKey(const Key('ledger-ytd-same-row')), findsOneWidget);
    final hero = tester.getTopLeft(find.byKey(const Key('ledger-market-value-hero')));
    final annual = tester.getTopLeft(find.byKey(const Key('ledger-ytd-same-row')));
    expect((hero.dy - annual.dy).abs(), lessThan(12));
    expect(annual.dx, greaterThan(hero.dx));
    expect(find.text('持股市值'), findsOneWidget);
    final pnl = find.byKey(const Key('holding-pnl-00719B'));
    final daily = find.byKey(const Key('holding-day-amount-00719B'));
    await tester.scrollUntilVisible(daily, 180, scrollable: find.byType(Scrollable).first);
    expect(pnl, findsOneWidget);
    expect(find.text('總損益'), findsWidgets);
    expect(find.text('當日損益'), findsWidgets);
    expect(find.text('0.3 萬元'), findsOneWidget);
    expect(tester.getTopLeft(pnl).dx, greaterThan(tester.getTopLeft(daily).dx));
    expect(find.text('30,000 股'), findsOneWidget);
    expect(find.text('00719B · 30,000 股'), findsNothing);
    expect(tester.takeException(), isNull);
  });


  testWidgets('390px holdings keep price, daily and total PnL on one row',
      (tester) async {
    _phone(tester);
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(_snapshot()), now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    final price = find.byKey(const Key('holding-latest-price-00719B'));
    final daily = find.byKey(const Key('holding-day-amount-00719B'));
    final pnl = find.byKey(const Key('holding-pnl-00719B'));
    await tester.scrollUntilVisible(price, 150,
        scrollable: find.byType(Scrollable).first);
    expect(find.byKey(const Key('ledger-holdings-single-row-header')),
        findsOneWidget);
    expect(find.byKey(const Key('holding-main-row-00719B')), findsOneWidget);
    expect(tester.getTopLeft(price).dx, lessThan(tester.getTopLeft(daily).dx));
    expect(tester.getTopLeft(daily).dx, lessThan(tester.getTopLeft(pnl).dx));
    expect((tester.getCenter(price).dy - tester.getCenter(daily).dy).abs(),
        lessThan(8));
    expect((tester.getCenter(daily).dy - tester.getCenter(pnl).dy).abs(),
        lessThan(8));
    expect(tester.getSize(find.byKey(const Key('holding-main-row-00719B')))
        .height, lessThan(85));
    expect(find.text('成本 31.16'), findsOneWidget);
    expect(find.text('30,000 股'), findsOneWidget);
    expect(find.text('00719B · 30,000 股'), findsNothing);
    expect(tester.takeException(), isNull);
  });

  testWidgets('dense holdings have aligned main and secondary rows with real gutters',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    final original = Map<String, dynamic>.from(
        (snapshot['positions'] as List).first as Map);
    snapshot['positions'] = <Map<String, dynamic>>[
      original,
      {
        ...original,
        'symbol': '3711',
        'stock_name': '日月光投控',
        'shares': '2000',
        'market_price': '605.00',
        'average_cost': '561.32',
        'day_change_amount': '88000',
        'change': '44.00',
        'change_percent': '0.0784',
        'unrealized_pnl': '87360',
        'unrealized_return': '0.08',
      },
      {
        ...original,
        'symbol': '5876',
        'stock_name': '上海商銀',
        'shares': '140000',
        'market_price': '50.80',
        'average_cost': '39.93',
        'day_change_amount': '-84000',
        'change': '-0.60',
        'change_percent': '-0.0117',
        'unrealized_pnl': '1521980',
        'unrealized_return': '0.27',
      },
    ];
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();

    for (final symbol in ['3711', '5876', '00719B']) {
      final mainRow = find.byKey(Key('holding-primary-row-$symbol'));
      final secondaryRow = find.byKey(Key('holding-secondary-row-$symbol'));
      await tester.scrollUntilVisible(secondaryRow, 120,
          scrollable: find.byType(Scrollable).first);
      expect(mainRow, findsOneWidget);
      expect(secondaryRow, findsOneWidget);
      // The four figures are on one horizontal band; the four supporting
      // details occupy another. No independent Column can straddle a neighbor.
      expect(tester.getBottomLeft(mainRow).dy,
          lessThan(tester.getTopLeft(secondaryRow).dy));
      expect(tester.getSize(find.byKey(Key('holding-main-row-$symbol'))).height,
          lessThan(85));

      final cost = find.byKey(Key('holding-cost-$symbol'));
      final move = find.byKey(Key('holding-daily-change-$symbol'));
      final costFit = find.ancestor(
          of: cost, matching: find.byType(FittedBox)).first;
      final moveFit = find.ancestor(
          of: move, matching: find.byType(FittedBox)).first;
      // Even 561.32 next to 44.00（7.84%） must have a visible gutter.
      expect(tester.getTopLeft(moveFit).dx -
          tester.getTopRight(costFit).dx, greaterThanOrEqualTo(5));
      expect((tester.getBottomLeft(costFit).dy -
          tester.getBottomLeft(moveFit).dy).abs(), lessThan(1));
    }
    expect(find.text('成本 561.32'), findsOneWidget);
    expect(find.text('44.00（7.84%）'), findsOneWidget);
    expect(find.text('1,521,980'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('daily PnL retains large amount but quotes smaller move (percent)',
      (tester) async {
    _phone(tester);
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(_snapshot()), now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    final dayAmount = find.byKey(const Key('holding-day-amount-00719B'));
    await tester.scrollUntilVisible(dayAmount, 150,
        scrollable: find.byType(Scrollable).first);
    final dayPercent = find.byKey(const Key('holding-daily-change-00719B'));
    final totalAmount = find.byKey(const Key('holding-pnl-00719B'));
    final totalPercent = find.byKey(const Key('holding-return-00719B'));
    final sizes = [dayAmount, dayPercent, totalAmount, totalPercent]
        .map((finder) => tester.widget<Text>(finder).style?.fontSize)
        .toList();
    expect(sizes, [18, 12, 18, 18]);
    expect(tester.widget<Text>(dayPercent).data, '0.10（0.32%）');
    expect(tester.widget<Text>(dayPercent).style!.color,
        fvDarkSignedColor('0.10'));
    expect(tester.widget<Text>(dayAmount).data, '3,000');
    expect(find.byTooltip('每股當日漲跌點數（漲跌幅），非整筆持股損益'),
        findsOneWidget);
    for (final finder in [dayAmount, dayPercent, totalAmount, totalPercent]) {
      expect(tester.widget<Text>(finder).maxLines, 1);
      expect(tester.widget<Text>(finder).softWrap, isFalse);
    }
    expect(tester.takeException(), isNull);
  });

  testWidgets('daily move shows negative per-share delta and percent in one label',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    final row = (snapshot['positions'] as List).first as Map;
    row['change'] = '-1.50';
    row['change_percent'] = '-0.0125';
    row['day_change_amount'] = '-45000';
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    final daily = find.byKey(const Key('holding-daily-change-00719B'));
    await tester.scrollUntilVisible(daily, 150,
        scrollable: find.byType(Scrollable).first);
    expect(tester.widget<Text>(daily).data, '1.50（1.25%）');
    expect(tester.widget<Text>(daily).style!.fontSize, 12);
    expect(tester.widget<Text>(daily).style!.color,
        fvDarkSignedColor('-1.50'));
    expect(tester.widget<Text>(
        find.byKey(const Key('holding-day-amount-00719B'))).data, '-45,000');
    expect(tester.takeException(), isNull);
  });

  testWidgets('daily missing price change is explicit, never guessed from percent',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    (snapshot['positions'] as List).first['change'] = null;
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    final daily = find.byKey(const Key('holding-daily-change-00719B'));
    await tester.scrollUntilVisible(daily, 150,
        scrollable: find.byType(Scrollable).first);
    expect(tester.widget<Text>(daily).data, '增減缺值');
    expect(tester.takeException(), isNull);
  });

  testWidgets('long share counts remain legible without ticker prefix',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    (snapshot['positions'] as List).first['shares'] = '123456789';
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    final shares = find.byKey(const Key('holding-shares-00719B'));
    await tester.scrollUntilVisible(shares, 150,
        scrollable: find.byType(Scrollable).first);
    expect(find.text('123,456,789 股'), findsOneWidget);
    expect(find.textContaining('00719B · 123,456,789'), findsNothing);
    final rowWidth = tester.getSize(
        find.byKey(const Key('holding-main-row-00719B'))).width;
    // The Text keeps its intrinsic width; FittedBox scales the painted glyphs
    // into the stock column. Verify the actual viewport, not raw Text size.
    final fit = find.ancestor(
        of: shares, matching: find.byType(FittedBox)).first;
    expect(tester.getSize(fit).width, lessThan(rowWidth * 0.4));
    expect(tester.takeException(), isNull);
  });

  testWidgets('narrow phone can scale individual amounts without row overflow',
      (tester) async {
    _phone(tester);
    tester.view.physicalSize = const Size(320, 730);
    await tester.pumpWidget(MaterialApp(
      home: MediaQuery(
        data: const MediaQueryData(textScaler: TextScaler.linear(1.25)),
        child: FinalLedgerPage(HoldingsP0Api(_snapshot()),
            now: () => DateTime.utc(2026, 10, 12, 7)),
      ),
    ));
    await tester.pumpAndSettle();
    final price = find.byKey(const Key('holding-latest-price-00719B'));
    await tester.scrollUntilVisible(price, 150,
        scrollable: find.byType(Scrollable).first);
    expect(find.byKey(const Key('holding-main-row-00719B')), findsOneWidget);
    expect(find.byKey(const Key('holding-day-amount-00719B')), findsOneWidget);
    expect(find.byKey(const Key('holding-pnl-00719B')), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Cash and total assets use one decimal ten-thousand TWD without double PnL',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    snapshot['cash'] = {
      'cash_status': 'available',
      'cash_balance': '345678.90',
      'currency': 'TWD',
    };
    snapshot['total_asset_value'] = '1279278.90';
    snapshot['asset_status'] = 'available';
    await tester.pumpWidget(MaterialApp(theme: ThemeData.dark(), home: FinalLedgerPage(
      HoldingsP0Api(snapshot), active: false,
      now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('ledger-total-assets')), findsOneWidget);
    final assetCard = tester.widget<Card>(find.byKey(const Key('ledger-total-assets')));
    expect(assetCard.color, Colors.white);
    final navigation = tester.widget<SegmentedButton<int>>(find.byType(SegmentedButton<int>));
    expect(navigation.style?.foregroundColor?.resolve({}), fvInk);
    expect(navigation.style?.foregroundColor?.resolve({WidgetState.selected}), Colors.white);
    expect(find.text('現金部位'), findsOneWidget);
    expect(find.text('現金＋持股市值'), findsOneWidget);
    expect(find.text('34.6 萬元'), findsOneWidget);
    expect(find.text('127.9 萬元'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Delayed TWSE quotes still render seven indicative holdings and assets',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    final original = Map<String, dynamic>.from(snapshot['positions'].first as Map);
    final other = <Map<String, dynamic>>[
      for (final symbol in ['1513', '2327', '2382', '3231', '5876'])
        {
          ...original,
          'symbol': symbol,
          'stock_name': '持股$symbol',
          'price_status': 'stale',
          'reference_eligible': true,
          'price_source': 'twse_mis',
          'price_date': '2026-10-16',
          'market_price': '100',
          'average_cost': '95',
          'unrealized_pnl': '500',
          'unrealized_return': '0.05263',
          'change': '1.5',
          'change_percent': '0.015',
          'day_change_amount': '150',
        },
    ];
    snapshot['positions'] = <Map<String, dynamic>>[
      for (final item in snapshot['positions'] as List)
        Map<String, dynamic>.from(item as Map),
      ...other,
    ];
    snapshot['items'] = <Map<String, dynamic>>[{
      'currency': 'TWD',
      'ledger_version': 357,
      'aggregate_status': 'withheld',
      'valuation_status': 'stale',
      'affected_symbols': const ['1513', '2327', '2382', '3231', '5876'],
      'priced_market_value': '933600',
      'priced_symbol_count': 1,
      'reference_status': 'available',
      'reference_price_dates': const ['2026-10-15', '2026-10-16'],
      'reference_priced_symbol_count': 6,
      'reference_market_value': '1433600',
      'reference_unrealized_pnl': '1300',
      'reference_unrealized_return': '0.0009',
    }];
    snapshot['cash'] = {'cash_status': 'available', 'cash_balance': '1811000'};
    snapshot['asset_status'] = 'incomplete_prices';
    snapshot['reference_asset_status'] = 'available';
    snapshot['reference_total_asset_value'] = '3244600';
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: FinalLedgerPage(
      HoldingsP0Api(snapshot), active: false,
      now: () => DateTime.utc(2026, 10, 16, 5, 12)))));
    await tester.pumpAndSettle();
    expect(find.text('持股參考市值'), findsOneWidget);
    expect(find.text('現金＋參考市值'), findsOneWidget);
    expect(find.text('324.5 萬元'), findsOneWidget);
    expect(find.text('143.4 萬元'), findsOneWidget);
    expect(find.textContaining('非正式收盤總額'), findsOneWidget);
    expect(find.text('總額暫不發布'), findsNothing);
    await tester.scrollUntilVisible(find.byKey(const Key('holding-pnl-5876')),
        170, scrollable: find.byType(Scrollable).first);
    expect(find.text('500'), findsWidgets);
    // The total-return cell is compact: no redundant 參考 suffix after %.
    // Stale/indicative status remains available on the stock-name tooltip.
    final totalReturn = tester.widget<Text>(
        find.byKey(const Key('holding-return-5876')));
    expect(totalReturn.data, endsWith('%'));
    expect(totalReturn.data, isNot(contains('參考')));
    expect(find.byTooltip('非即時參考報價'), findsWidgets);
    expect(find.textContaining('非正式收盤總額'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('One genuinely unpriced holding still shows known value and coverage first',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    snapshot['positions'] = <Map<String, dynamic>>[
      for (final item in snapshot['positions'] as List)
        Map<String, dynamic>.from(item as Map),
      {
        'symbol': '1513', 'stock_name': '中興電', 'currency': 'TWD',
        'shares': '4000', 'average_cost': '166', 'market_price': null,
        'unrealized_pnl': null, 'reference_eligible': false,
        'price_status': 'missing',
      },
    ];
    snapshot['items'] = <Map<String, dynamic>>[{
      'currency': 'TWD', 'ledger_version': 357,
      'aggregate_status': 'withheld', 'valuation_status': 'partial',
      'affected_symbols': const ['1513'],
      'reference_status': 'incomplete',
      'reference_priced_symbol_count': 1,
      'reference_total_symbol_count': 2,
      'reference_unpriced_symbols': const ['1513'],
      'reference_priced_market_value': '933600',
      'reference_priced_unrealized_pnl': '-1200',
      'reference_priced_unrealized_return': '-0.00128',
    }];
    snapshot['cash'] = {'cash_status': 'available', 'cash_balance': '1811000'};
    snapshot['asset_status'] = 'incomplete_prices';
    snapshot['reference_partial_asset_status'] = 'partial';
    snapshot['reference_partial_asset_value'] = '2744600';
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: FinalLedgerPage(
      HoldingsP0Api(snapshot), active: false,
      now: () => DateTime.utc(2026, 10, 16, 5, 12)))));
    await tester.pumpAndSettle();
    expect(find.text('持股已計價小計'), findsOneWidget);
    expect(find.text('93.4 萬元'), findsOneWidget);
    expect(find.text('現金＋已計價部分'), findsOneWidget);
    expect(find.text('274.5 萬元'), findsOneWidget);
    expect(find.textContaining('已計價 1/2 檔'), findsOneWidget);
    expect(find.text('總額暫不發布'), findsNothing);
    await tester.scrollUntilVisible(find.byKey(const Key('holding-pnl-1513')),
        160, scrollable: find.byType(Scrollable).first);
    expect(find.text('待估值'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('No priced portfolio total displays missing rather than fabricating assets',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot(missing: true);
    snapshot['cash'] = {'cash_status': 'available', 'cash_balance': '100000'};
    snapshot['total_asset_value'] = null;
    snapshot['asset_status'] = 'incomplete_prices';
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), active: false,
      now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    expect(find.text('10.0 萬元'), findsOneWidget);
    expect(find.text('待完整估值'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Desktop Ledger uses bounded content rail with one readable Hero',
      (tester) async {
    tester.view.physicalSize = const Size(1280, 850);
    tester.view.devicePixelRatio = 1;
    addTearDown(tester.view.resetPhysicalSize);
    addTearDown(tester.view.resetDevicePixelRatio);
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(_snapshot()), active: false,
      now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    expect(tester.getSize(find.byKey(const Key('final-ledger-scroll'))).width,
      lessThanOrEqualTo(940));
    expect(find.byKey(const Key('ledger-market-value-hero')), findsOneWidget);
    expect(find.text('持股市值'), findsOneWidget);
    expect(find.text('本年已實現損益'), findsOneWidget);
    expect(find.text('ledger v5'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('P0 Owner can manually recalculate when YTD and holdings are already available',
      (tester) async {
    _phone(tester);
    final api = HoldingsP0Api(_snapshot());
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: FinalLedgerPage(api,
      active: false, now: () => DateTime.utc(2026,10,12,7)))));
    await tester.pumpAndSettle();
    // Current-year history is empty => YTD displays zero (not "pending").
    // The manual recovery entry must still exist and be actionable.
    final recalc = find.byKey(const Key('recalculate-pnl'));
    expect(recalc, findsOneWidget);
    await tester.ensureVisible(recalc);
    await tester.pump();
    await tester.tap(recalc);
    await tester.pump();
    expect(api.posts, contains('/api/v1/me/journal/recalculate'));
    expect(find.text('本年已實現損益已更新'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('P0 Owner can retry a failed queue even with available holdings',
      (tester) async {
    _phone(tester);
    final api = HoldingsP0Api(_snapshot())..queueStatus = 'FAILED';
    await tester.pumpWidget(MaterialApp(home: Scaffold(body: FinalLedgerPage(api,
      active: false, now: () => DateTime.utc(2026,10,12,7)))));
    await tester.pumpAndSettle();
    final recalc = find.byKey(const Key('recalculate-pnl'));
    expect(recalc, findsOneWidget);
    await tester.ensureVisible(recalc);
    await tester.pump();
    expect(find.text('重新嘗試'), findsOneWidget);
    await tester.tap(recalc);
    await tester.pump();
    expect(api.posts, contains('/api/v1/me/journal/recalculate'));
    expect(tester.takeException(), isNull);
  });

  testWidgets('Missing 0050 daily reference leaves a visible six-of-seven daily subtotal',
      (tester) async {
    _phone(tester);
    final snapshot = _snapshot();
    final original = Map<String, dynamic>.from(snapshot['positions'].first as Map);
    snapshot['positions'] = <Map<String, dynamic>>[
      original,
      {
        ...original,
        'symbol': '0050',
        'stock_name': '元大台灣50',
        'shares': '5000',
        'market_price': '98.10',
        'average_cost': '99.91',
        'unrealized_pnl': '-9035',
        'change': null,
        'change_percent': null,
        'day_change_amount': null,
      },
    ];
    final aggregate = Map<String, dynamic>.from(snapshot['items'].first as Map);
    aggregate.addAll({
      'day_change_amount': null,
      'priced_day_change_amount': '3000',
      'day_change_status': 'incomplete',
      'day_priced_symbol_count': 1,
      'day_unpriced_symbols': ['0050'],
    });
    snapshot['items'] = [aggregate];
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(snapshot), active: false,
      now: () => DateTime.utc(2026, 10, 12, 7))));
    await tester.pumpAndSettle();
    expect(find.text('當日損益小計'), findsOneWidget);
    expect(find.text('0.3 萬元'), findsOneWidget);
    expect(find.textContaining('部分 1/2 檔 · 不含缺價'), findsOneWidget);
    await tester.scrollUntilVisible(find.byKey(const Key('holding-daily-change-0050')),
      180, scrollable: find.byType(Scrollable).first);
    expect(find.text('待行情'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Missing ETF quote keeps shares and cost without inventing PnL',
      (tester) async {
    _phone(tester);
    await tester.pumpWidget(MaterialApp(home: FinalLedgerPage(
      HoldingsP0Api(_snapshot(missing: true)),
      now: () => DateTime.utc(2026,10,12,7))));
    await tester.pumpAndSettle();
    expect(find.text('總額暫不發布'), findsWidgets);
    await tester.scrollUntilVisible(find.byKey(const Key('holding-pnl-00719B')),
      180, scrollable: find.byType(Scrollable).first);
    expect(find.text('30,000 股'), findsOneWidget);
    expect(find.text('00719B · 30,000 股'), findsNothing);
    expect(find.text('成本 31.16'), findsOneWidget);
    expect(find.text('待估值'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
  testWidgets('bond ETF stock detail hides equity-only financial and institutional chips',
      (tester) async {
    _phone(tester);
    final api = HoldingsP0Api(_snapshot());
    await tester.pumpWidget(MaterialApp(home: FinalStockDetailPage(
      api: api, symbol: '00719B')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('stock-section-summary')), findsOneWidget);
    expect(find.byKey(const Key('stock-section-intraday')), findsOneWidget);
    expect(find.byKey(const Key('stock-section-kline')), findsOneWidget);
    expect(find.byKey(const Key('stock-section-dividend')), findsOneWidget);
    expect(find.byKey(const Key('stock-section-profile')), findsOneWidget);
    expect(find.byKey(const Key('stock-section-safety')), findsNothing);
    expect(find.byKey(const Key('stock-section-chips_valuation')), findsNothing);
    expect(find.byKey(const Key('stock-section-financials')), findsNothing);
    expect(find.byKey(const Key('visual-tab-pe')), findsNothing);
    expect(find.byKey(const Key('visual-tab-foreign')), findsNothing);
    expect(find.byKey(const Key('visual-tab-events')), findsNothing);
    await tester.tap(find.byKey(const Key('stock-section-profile')));
    await tester.pumpAndSettle();
    expect(find.byKey(const Key('stock-etf-profile-view')), findsOneWidget);
    expect(find.byKey(const Key('stock-profile-table-view')), findsNothing);
    expect(tester.takeException(), isNull);
  });

}
