import 'dart:async';
import 'final_changes.dart';

import 'package:flutter/material.dart';

import 'final_charts.dart';
import 'final_stock_detail_v2.dart';
import 'final_stock_fundamentals.dart';
import 'final_perf.dart';
import 'final_analysis.dart';
import 'final_visual_common.dart';
import 'final_visual_series.dart';
import 'main.dart' as legacy;

int _usableVisualSeriesPoints(Map<String, dynamic> series) {
  // An explicit null marker is a gap, not a usable chart observation.
  final valid = fvRows(series['points'])
      .where((item) => fvChartNumber(fvMap(item)['value']) != null)
      .length;
  if (series['usable_points'] == null) return valid;
  final declared = fvInt(series['usable_points']);
  return declared < valid ? declared : valid;
}

FvTableSummary _visualTableSummary(String? metric) => switch (metric) {
      'revenue' ||
      'foreign' ||
      'investment_trust' ||
      'dealer' ||
      'day_trade_shares' =>
        FvTableSummary.sum,
      'pe' || 'pb' || 'yield' => FvTableSummary.average,
      _ => FvTableSummary.latest,
    };

Widget _twoYearValuationCard(Map<String, dynamic> series, String label) {
  final profile = fvMap(series['two_year_profile']);
  final status = fvText(profile['status'], missing: 'unavailable');
  final ready = status == 'ready';
  final months = fvText(profile['months_with_valid_observation'], missing: '0');
  final count = fvText(profile['count'], missing: '0');
  final since = fvText(profile['earliest']);
  final until = fvText(profile['latest']);
  final rank = fvNumber(profile['percentile_midrank']);
  final monthly = fvRows(profile['monthly_points']);
  return fvPanel(
      child: Column(
    crossAxisAlignment: CrossAxisAlignment.start,
    children: [
      Text(
          label +
              (ready
                  ? ' · 兩年歷史區間'
                  : status == 'partial_history'
                      ? ' · 已有歷史（未達兩年）'
                      : ' · 兩年歷史尚未就緒'),
          style: const TextStyle(fontWeight: FontWeight.w800, color: fvInk)),
      const SizedBox(height: 6),
      Text(
          '實際 ' +
              since +
              ' ～ ' +
              until +
              ' · ' +
              months +
              ' 個月份、' +
              count +
              ' 個有效日',
          style: const TextStyle(color: fvMuted, fontSize: 12)),
      if (ready) ...[
        const SizedBox(height: 7),
        Text(
            '低 ' +
                fvText(profile['min']) +
                ' · P25 ' +
                fvText(profile['quartile_25']) +
                ' · 中位 ' +
                fvText(profile['median']) +
                ' · P75 ' +
                fvText(profile['quartile_75']) +
                ' · 高 ' +
                fvText(profile['max']),
            style: const TextStyle(fontSize: 12, color: fvInk)),
        if (rank != null) ...[
          const SizedBox(height: 6),
          LinearProgressIndicator(value: (rank / 100).clamp(0.0, 1.0)),
          Text(
              '最新 ' +
                  fvText(profile['latest_value']) +
                  ' 倍 · 兩年歷史分位 ' +
                  rank.toStringAsFixed(1) +
                  '%',
              style: const TextStyle(color: fvMuted, fontSize: 12)),
        ],
        if (monthly.length >= 2) ...[
          const SizedBox(height: 8),
          FvVisualSeriesChart(
              rows: monthly,
              label: label + ' 每月實際中位數',
              unit: 'times',
              height: 164),
        ],
      ] else ...[
        const SizedBox(height: 5),
        const Text('官方有效歷史不足，暫不發布兩年分位；短期 PE/PB 仍可閱讀。',
            style: TextStyle(color: fvMuted, fontSize: 12)),
      ],
      const SizedBox(height: 4),
      const Text('來源：TWSE 官方歷史估值；事後回溯分布，非當時可得的 PIT 回測。',
          style: TextStyle(color: fvMuted, fontSize: 11)),
    ],
  ));
}

class FinalStockDetailPage extends StatefulWidget {
  const FinalStockDetailPage(
      {required this.api, required this.symbol, super.key});

  final legacy.Api api;
  final String symbol;

  @override
  State<FinalStockDetailPage> createState() => _FinalStockDetailPageState();
}

class _FinalStockDetailPageState extends State<FinalStockDetailPage>
    with WidgetsBindingObserver {
  final values = <String, dynamic>{};
  Timer? quoteTimer;
  Timer? _insightPollTimer;
  bool _refreshingInsight = false;
  String? _insightRefreshError;
  int _insightPollCount = 0;
  bool foreground = true;
  final errors = <String>{};
  bool loading = true;
  bool klineLoading = false;
  bool klineRequested = false;
  int klineGeneration = 0;
  int chartDays = 66;
  bool candleChart = false;
  String techIndicator = 'none'; // 'none' | 'kd' | 'macd' | 'rsi'
  bool get showKd => techIndicator == 'kd';
  String section = 'overview';
  String pricePeriod = 'day';
  final scrollController = ScrollController();
  String? selectedVisual;
  final loadingVisual = <String>{};
  int primaryGeneration = 0;
  // Ignore responses from an earlier A→B→A navigation or an older refresh.
  int requestEpoch = 0;
  final requestVersions = <String, int>{};

  // Requests are bounded independently: one slow optional card never holds the page.
  Future<dynamic> safe(String key, String path) async {
    final stopwatch = Stopwatch()..start();
    final requestedSymbol = widget.symbol;
    final requestedApi = widget.api;
    final epoch = requestEpoch;
    final version = (requestVersions[key] ?? 0) + 1;
    requestVersions[key] = version;
    bool current() =>
        mounted &&
        requestEpoch == epoch &&
        requestVersions[key] == version &&
        widget.symbol == requestedSymbol &&
        identical(widget.api, requestedApi);
    try {
      final value =
          await requestedApi.get(path).timeout(const Duration(seconds: 9));
      if (current()) {
        setState(() {
          values[key] = value;
          errors.remove(key);
        });
      }
      return value;
    } catch (error) {
      if (current()) {
        if (key == 'kline') {
          // Keep failure evidence without tokens, response bodies or Owner data.
          final kind = error is TimeoutException
              ? 'timeout'
              : error is FormatException
                  ? 'invalid_response'
                  : 'request_failed';
          debugPrint('stock_chart_read_failed symbol=$requestedSymbol '
              'kind=$kind elapsed_ms=${stopwatch.elapsedMilliseconds}');
        }
        setState(() => errors.add(key));
      }
      return null;
    }
  }

  bool get marketHours {
    final taipei = DateTime.now().toUtc().add(const Duration(hours: 8));
    final minutes = taipei.hour * 60 + taipei.minute;
    return taipei.weekday <= 5 && minutes >= 540 && minutes < 810;
  }

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    foreground = WidgetsBinding.instance.lifecycleState == null ||
        WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed;
    loadPrimary();
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _startQuoteTimer();
    });
  }

  @override
  void didUpdateWidget(covariant FinalStockDetailPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.symbol != widget.symbol ||
        !identical(oldWidget.api, widget.api)) {
      quoteTimer?.cancel();
      _insightPollTimer?.cancel();
      _refreshingInsight = false;
      _insightRefreshError = null;
      _insightPollCount = 0;
      requestEpoch++;
      requestVersions.clear();
      values.clear();
      errors.clear();
      klineRequested = false;
      klineLoading = false;
      chartDays = 66;
      section = 'overview';
      pricePeriod = 'day';
      candleChart = false;
      techIndicator = 'none';
      selectedVisual = null;
      loadingVisual.clear();
      unawaited(loadPrimary());
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _startQuoteTimer();
      });
    }
  }

  void _startQuoteTimer() {
    quoteTimer?.cancel();
    if (foreground &&
        marketHours &&
        (ModalRoute.of(context)?.isCurrent ?? true)) {
      quoteTimer = Timer.periodic(const Duration(minutes: 1), (_) {
        if (!foreground ||
            !marketHours ||
            !(ModalRoute.of(context)?.isCurrent ?? true)) {
          quoteTimer?.cancel();
        } else {
          safe('header',
              '/api/v1/public/stock-header/${Uri.encodeComponent(widget.symbol)}');
          safe('quotes', '/api/v1/me/portfolio/quotes');
        }
      });
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    foreground = state == AppLifecycleState.resumed;
    if (foreground) {
      // Resume only the visible stock route; hidden detail pages must not
      // wake Shioaji upstream demand when the app returns to foreground.
      if (ModalRoute.of(context)?.isCurrent ?? true) {
        safe('header',
            '/api/v1/public/stock-header/${Uri.encodeComponent(widget.symbol)}');
        safe('quotes', '/api/v1/me/portfolio/quotes');
      }
      _startQuoteTimer();
    } else {
      quoteTimer?.cancel();
    }
  }

  @override
  void dispose() {
    quoteTimer?.cancel();
    _insightPollTimer?.cancel();
    scrollController.dispose();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  String _currentInsightGeneratedAt() {
    final changes = fvMap(values['changes']);
    final v2 = fvMap(changes['insight_v2']);
    final meta = fvMap(v2['generation_meta']);
    return fvText(meta['generated_at'], missing: '');
  }

  Future<void> _refreshInsightV2() async {
    if (_refreshingInsight) return;
    _insightPollTimer?.cancel();
    final baselineTs = _currentInsightGeneratedAt();
    final requestedSymbol = widget.symbol;
    final epoch = requestEpoch;
    setState(() {
      _refreshingInsight = true;
      _insightRefreshError = null;
      _insightPollCount = 0;
    });
    try {
      await widget.api
          .post(
            '/api/v1/me/analysis/${Uri.encodeComponent(requestedSymbol)}/insight-v2/refresh',
            {},
          )
          .timeout(const Duration(seconds: 15));
      if (!mounted || epoch != requestEpoch || widget.symbol != requestedSymbol) return;
      _insightPollTimer = Timer.periodic(const Duration(seconds: 4), (timer) async {
        if (!mounted || epoch != requestEpoch || widget.symbol != requestedSymbol) {
          timer.cancel();
          return;
        }
        _insightPollCount += 1;
        await safe(
          'changes',
          '/api/v1/me/analysis/${Uri.encodeComponent(requestedSymbol)}/changes',
        );
        if (!mounted || epoch != requestEpoch || widget.symbol != requestedSymbol) {
          timer.cancel();
          return;
        }
        final updatedTs = _currentInsightGeneratedAt();
        if (updatedTs.isNotEmpty && updatedTs != baselineTs) {
          timer.cancel();
          setState(() {
            _refreshingInsight = false;
            _insightRefreshError = null;
          });
        } else if (_insightPollCount >= 12) {
          timer.cancel();
          setState(() {
            _refreshingInsight = false;
            _insightRefreshError = 'AI 洞察仍在背景處理中，請稍後重新整理查看。';
          });
        }
      });
    } catch (e) {
      if (!mounted || epoch != requestEpoch || widget.symbol != requestedSymbol) return;
      final msg = e.toString().replaceFirst('Exception: ', '').trim();
      setState(() {
        _refreshingInsight = false;
        _insightRefreshError = msg.isEmpty ? 'AI 洞察更新暫時無法送出，請稍後再試。' : msg;
      });
    }
  }

  Future<void> loadPrimary() async {
    final generation = ++primaryGeneration;
    final stopwatch = Stopwatch()..start();
    if (mounted) setState(() => loading = true);
    // All secondary requests are independent of the initial price/holdings view.
    unawaited(safe('changes',
        '/api/v1/me/analysis/${Uri.encodeComponent(widget.symbol)}/changes'));
    unawaited(safe('health',
        '/api/v1/public/stock-health/${Uri.encodeComponent(widget.symbol)}'));
    unawaited(safe('detail-v2',
        '/api/v1/public/stocks/${Uri.encodeComponent(widget.symbol)}/detail-v2'));
    unawaited(loadKline());
    try {
      await Future.wait([
        safe('header',
            '/api/v1/public/stock-header/${Uri.encodeComponent(widget.symbol)}'),
        loadHoldings(),
      ]);
    } finally {
      stopwatch.stop();
      FinalPerf.recordCore('stock-detail', stopwatch.elapsed);
      if (mounted && generation == primaryGeneration) {
        setState(() => loading = false);
      }
    }
  }

  Future<void> loadHoldings() async {
    final epoch = requestEpoch;
    final snapshot = await safe('quotes', '/api/v1/me/portfolio/snapshot');
    if (!mounted || epoch != requestEpoch) return;
    if (snapshot is Map && snapshot['positions'] is List) return;
    await Future.wait([
      safe('quotes', '/api/v1/me/portfolio/quotes'),
      safe('positions', '/api/v1/me/journal/positions'),
    ]);
  }

  Future<void> loadKline({bool force = false}) async {
    final requestedSymbol = widget.symbol;
    final epoch = requestEpoch;
    if (klineRequested && !force) return;
    if (!mounted) return;
    final generation = ++klineGeneration;
    setState(() {
      klineRequested = true;
      klineLoading = true;
    });
    final first = await safe(
        'kline', '/api/v1/public/kline/${Uri.encodeComponent(widget.symbol)}');
    if (chartDays > 200 &&
        first != null &&
        mounted &&
        generation == klineGeneration &&
        epoch == requestEpoch &&
        requestedSymbol == widget.symbol) {
      final older = await safe('kline-older',
          '/api/v1/public/kline/${Uri.encodeComponent(widget.symbol)}?limit=64&offset=200');
      if (older != null &&
          mounted &&
          generation == klineGeneration &&
          epoch == requestEpoch &&
          requestedSymbol == widget.symbol) {
        setState(() => values['kline'] = [...fvRows(first), ...fvRows(older)]);
      }
    }
    if (mounted &&
        generation == klineGeneration &&
        epoch == requestEpoch &&
        requestedSymbol == widget.symbol) {
      setState(() => klineLoading = false);
    }
  }

  void _openExpandedChart() {
    final rows = fvRows(values['kline']);
    final period = fvMap(values['price-$pricePeriod']);
    if (candleChart ? fvRows(period['bars']).isEmpty : rows.isEmpty) return;
    showDialog<void>(
      context: context,
      builder: (dialogContext) => Dialog(
        insetPadding: const EdgeInsets.all(12),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: SizedBox(
            height: MediaQuery.sizeOf(dialogContext).height * .70,
            child: Column(
              children: [
                Row(children: [
                  const Expanded(
                      child: Text('價格與量能 · 捏合縮放圖表',
                          style: TextStyle(
                              color: fvInk, fontWeight: FontWeight.w800))),
                  IconButton(
                      tooltip: '關閉圖表',
                      onPressed: () => Navigator.pop(dialogContext),
                      icon: const Icon(Icons.close)),
                ]),
                Expanded(
                    child: InteractiveViewer(
                  minScale: 1,
                  maxScale: 3,
                  child: SizedBox(
                    width: MediaQuery.sizeOf(dialogContext).width - 48,
                    child: candleChart
                        ? SingleChildScrollView(
                            child: FvPeriodKChart(
                                payload: period,
                                maxBars: chartDays,
                                showKd: showKd,
                                indicator: techIndicator))
                        : FvKlineChart(
                            rows: rows,
                            maxPoints: chartDays,
                            chartHeight: 280,
                            candlesticks: candleChart,
                            showKd: showKd),
                  ),
                )),
              ],
            ),
          ),
        ),
      ),
    );
  }

  void openSection(String next) {
    setState(() {
      section = next;
      selectedVisual = switch (next) {
        'fundamentals' => 'revenue',
        'valuation' => 'pe',
        'chips' => 'foreign',
        _ => null,
      };
    });
    if (scrollController.hasClients) scrollController.jumpTo(0);
    if (selectedVisual != null) openVisual(selectedVisual!, setVisual: false);
  }

  Future<void> loadPriceSeries(String period, {bool force = false}) async {
    final key = 'price-$period';
    if (loadingVisual.contains(key) ||
        (!force && values.containsKey(key) && !errors.contains(key))) return;
    final epoch = requestEpoch;
    setState(() => loadingVisual.add(key));
    await safe(key,
        '/api/v1/public/stocks/${Uri.encodeComponent(widget.symbol)}/price-series?period=$period&limit=300');
    if (mounted && epoch == requestEpoch) {
      setState(() => loadingVisual.remove(key));
    }
  }

  Future<void> openPeRiver() async {
    setState(() => selectedVisual = 'pe_river');
    if (fvRows(values['kline']).length < 100) {
      chartDays = 264;
      loadKline(force: true);
    } else {
      loadKline(force: false);
    }
    await openVisual('eps', setVisual: false);
  }

  Future<void> openVisual(String metric, {bool setVisual = true}) async {
    if (setVisual) setState(() => selectedVisual = metric);
    if (metric == 'revenue' || metric == 'eps') {
      unawaited(loadPriceSeries('month'));
    }
    if (!const {
      'pe',
      'pb',
      'yield',
      'foreign',
      'investment_trust',
      'dealer',
      'revenue',
      'eps',
      'margin_balance',
      'margin_short_balance',
      'sbl_short_balance',
      'day_trade_shares',
    }.contains(metric)) return;
    final key = 'visual-$metric';
    if ((values.containsKey(key) && !errors.contains(key)) ||
        loadingVisual.contains(key)) return;
    setState(() => loadingVisual.add(key));
    final symbol = widget.symbol;
    final epoch = requestEpoch;
    await safe(key,
        '/api/v1/public/stocks/${Uri.encodeComponent(symbol)}/visual-series?metric=$metric&limit=120');
    if (mounted && epoch == requestEpoch && widget.symbol == symbol) {
      setState(() => loadingVisual.remove(key));
    }
  }

  void expandVisual(Map<String, dynamic> result, String label) {
    final points = fvRows(result['points']);
    if (_usableVisualSeriesPoints(result) < 2) return;
    showDialog<void>(
        context: context,
        builder: (ctx) => Dialog(
              insetPadding:
                  const EdgeInsets.symmetric(horizontal: 12, vertical: 28),
              child: Padding(
                  padding: const EdgeInsets.all(12),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Row(children: [
                        Expanded(
                            child: Text('$label · 捏合放大',
                                style: const TextStyle(
                                    fontWeight: FontWeight.w800))),
                        IconButton(
                            tooltip: '關閉估值圖',
                            icon: const Icon(Icons.close),
                            onPressed: () => Navigator.pop(ctx)),
                      ]),
                      InteractiveViewer(
                          minScale: 1,
                          maxScale: 3,
                          child: SizedBox(
                              width: MediaQuery.sizeOf(ctx).width - 48,
                              child: FvVisualSeriesChart(
                                  rows: points,
                                  label: label,
                                  unit: fvText(result['unit']),
                                  height: 270,
                                  dailyTable: !const {'revenue', 'eps'}
                                      .contains(selectedVisual),
                                  tableSummary:
                                      _visualTableSummary(selectedVisual),
                                  bars: const {
                                    'foreign',
                                    'investment_trust',
                                    'dealer',
                                    'revenue',
                                    'eps',
                                    'day_trade_shares',
                                  }.contains(result['metric'])))),
                    ],
                  )),
            ));
  }

  List<dynamic> get positions {
    final quotePayload = fvMap(values['quotes']);
    final source = quotePayload['positions'] is List
        ? quotePayload['positions'] as List
        : fvRows(values['positions']);
    return source
        .where((item) =>
            fvText(fvMap(item)['symbol'], missing: '') == widget.symbol)
        .toList();
  }

  @override
  Widget build(BuildContext context) {
    final report = fvMap(values['health']);
    final reportData = fvMap(report['data']);
    final health = reportData.isNotEmpty ? reportData : report;
    final header = fvMap(values['header']);
    final kind = fvText(header['instrument_kind'], missing: '').toUpperCase();
    // Verified class wins. Legacy 0-prefix ETF identifiers are conservative
    // fallbacks until the instrument kind is available from an upgraded API.
    final nonEquity = kind.isNotEmpty
        ? !const {'COMMON_STOCK', 'STOCK', 'EQUITY'}.contains(kind)
        : widget.symbol.startsWith('0') &&
            widget.symbol.length >= 5 &&
            widget.symbol.length <= 7;
    final name = fvText(
      header['stock_name'] ?? health['stock_name'] ?? health['name'],
      missing: widget.symbol,
    );
    final position =
        positions.isEmpty ? <String, dynamic>{} : fvMap(positions.first);
    final evidence = fvMap(
      report['provenance'] ?? health['provenance'] ?? health['sources'],
    );
    final detailV2 = fvMap(values['detail-v2']);
    final latestCloseNum = fvNumber(header['close']);

    return Scaffold(
      backgroundColor: fvCanvas,
      appBar: AppBar(
        backgroundColor: fvCanvas,
        surfaceTintColor: fvCanvas,
        elevation: 0,
        foregroundColor: fvInk,
        title: Text(
          '${widget.symbol} $name',
          style: const TextStyle(fontWeight: FontWeight.w800),
        ),
      ),
      body: Column(children: [
        Material(
            color: fvCanvas,
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 6),
              child: Row(children: [
                for (final entry in {
                  'overview': '總覽',
                  'technical': '技術',
                  if (!nonEquity) ...{
                    'fundamentals': '營運',
                    'valuation': '估值',
                    'chips': '籌碼',
                  },
                  'research': '研究',
                }.entries)
                  Padding(
                      padding: const EdgeInsets.only(right: 8),
                      child: ChoiceChip(
                        key: Key('stock-section-${entry.key}'),
                        label: Text(entry.value),
                        selected: section == entry.key,
                        onSelected: (_) => openSection(entry.key),
                      )),
              ]),
            )),
        Expanded(
            child: Center(
                child: SizedBox(
                    width: 960,
                    child: RefreshIndicator(
                      onRefresh: () async {
                        await loadPrimary();
                        if (!mounted) return;
                        if (section == 'technical' && candleChart) {
                          await loadPriceSeries(pricePeriod, force: true);
                        } else if (selectedVisual != null &&
                            section != 'research') {
                          final metric = selectedVisual == 'pe_river'
                              ? 'eps'
                              : selectedVisual!;
                          values.remove('visual-$metric');
                          await openVisual(metric, setVisual: false);
                        }
                      },
                      child: ListView(
                        controller: scrollController,
                        key: const Key('final-stock-detail-scroll'),
                        padding: const EdgeInsets.fromLTRB(18, 8, 18, 40),
                        children: [
                          fvPanel(
                            tone: FvCardTone.mint,
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    Expanded(
                                      child: Text(
                                        name,
                                        style: const TextStyle(
                                          color: fvInk,
                                          fontSize: 25,
                                          fontWeight: FontWeight.w800,
                                        ),
                                      ),
                                    ),
                                    fvStatusPill(
                                      header['price_status'] ??
                                          (loading ? 'partial' : 'missing'),
                                    ),
                                  ],
                                ),
                                const SizedBox(height: 3),
                                Text(widget.symbol,
                                    style: const TextStyle(color: fvMuted)),
                                const SizedBox(height: 8),
                                Text(
                                  legacy.accountingNumber(header['close'],
                                      decimals: 2, missing: '尚未取得'),
                                  key: const Key('stock-price-value'),
                                  style: const TextStyle(
                                      color: fvInk,
                                      fontSize: 30,
                                      fontWeight: FontWeight.w800),
                                ),
                                Wrap(
                                  spacing: 8,
                                  runSpacing: 4,
                                  crossAxisAlignment: WrapCrossAlignment.center,
                                  children: [
                                    Text(
                                      '${(header['price_source'] == 'twse_mis' || header['price_source'] == 'shioaji') ? '盤中最新價' : '正式收盤價'} · 行情日 ${fvText(header['trade_date'])}',
                                      style: const TextStyle(
                                          color: fvMuted, fontSize: 12),
                                    ),
                                    if (header['change'] != null)
                                      Text(
                                        '${fvNumber(header['change']) != null && fvNumber(header['change'])! > 0 ? '▲ +' : fvNumber(header['change']) != null && fvNumber(header['change'])! < 0 ? '▼ ' : ''}${legacy.accountingNumber(header['change'], decimals: 2)} (${fvSignedPercent(header['change_percent'])})',
                                        key: const Key('stock-price-change'),
                                        style: TextStyle(
                                          color:
                                              fvSignedColor(header['change']),
                                          fontWeight: FontWeight.w800,
                                        ),
                                      ),
                                  ],
                                ),
                                if (errors.contains('header'))
                                  const Text('報價更新失敗，顯示上次有效資料',
                                      style: TextStyle(
                                          color: fvMuted, fontSize: 11)),
                              ],
                            ),
                          ),
                          if (position.isNotEmpty)
                            fvSectionTitle(context, '我的持股'),
                          if (fvMap(values['quotes'])['positions'] is! List &&
                              values['positions'] is! List)
                            fvBoundedState(loading ? '持股資料載入中' : '持股資料尚未取得')
                          else if (position.isNotEmpty)
                            fvPanel(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    '持有 ${legacy.accountingNumber(position['shares'])} 股',
                                    style: const TextStyle(
                                      color: fvInk,
                                      fontSize: 18,
                                      fontWeight: FontWeight.w800,
                                    ),
                                  ),
                                  const SizedBox(height: 7),
                                  Text(
                                    '平均成本 ${legacy.accountingNumber(position['average_cost'], decimals: 2)} · 現價 ${legacy.accountingNumber(position['market_price'], decimals: 2, missing: '缺價')}',
                                    style: const TextStyle(color: fvInk),
                                  ),
                                  Text(
                                    '未實現損益 ${legacy.accountingNumber(position['unrealized_pnl'], missing: '資料不足')} · ${legacy.portfolioReturnLabel(position['unrealized_return'])}',
                                    key: const Key('stock-unrealized-pnl'),
                                    style: TextStyle(
                                      color: fvSignedColor(
                                          position['unrealized_pnl']),
                                      fontWeight: FontWeight.w800,
                                    ),
                                  ),
                                  const SizedBox(height: 7),
                                  Text(
                                    '${position['valuation_date'] == null ? '報價估值' : '估值日 ${fvText(position['valuation_date'])}'} · 行情日 ${fvText(position['price_date'])}',
                                    style: const TextStyle(
                                        color: fvMuted, fontSize: 11),
                                  ),
                                ],
                              ),
                            ),
                          if (section == 'overview' && !nonEquity) ...[
                            if (fvMap(detailV2['investor_conferences_v1']).isNotEmpty)
                              FvInvestorConferenceCard(
                                conferences: fvMap(detailV2['investor_conferences_v1']),
                                compact: true,
                              ),
                            FinalChangeCard(
                              fvMap(values['changes']),
                              onRefreshInsight: _refreshInsightV2,
                              refreshingInsight: _refreshingInsight,
                              refreshError: _insightRefreshError,
                            ),
                            if (errors.contains('changes'))
                              TextButton(
                                  onPressed: () => safe('changes',
                                      '/api/v1/me/analysis/${Uri.encodeComponent(widget.symbol)}/changes'),
                                  child: const Text('異動資料暫未更新，重試')),
                          ],
                          if (const {'fundamentals', 'valuation', 'chips'}
                              .contains(section)) ...[
                            fvSectionTitle(
                                context,
                                switch (section) {
                                  'fundamentals' => '公司營運',
                                  'valuation' => '價格與估值',
                                  _ => '法人動向',
                                }),
                            Wrap(spacing: 7, runSpacing: 7, children: [
                              for (final entry in (switch (section) {
                                'fundamentals' => const {
                                    'revenue': '月營收',
                                    'eps': 'EPS'
                                  },
                                'valuation' => const {
                                    'pe': '本益比',
                                    'pb': '股價淨值比',
                                    'yield': '殖利率',
                                    'pe_river': '本益比河流圖'
                                  },
                                _ => const {
                                    'foreign': '外資',
                                    'investment_trust': '投信',
                                    'dealer': '自營商',
                                    'margin_balance': '融資餘額',
                                    'margin_short_balance': '融券餘額',
                                    'sbl_short_balance': '借券賣出',
                                    'day_trade_shares': '當沖量',
                                  },
                              })
                                  .entries)
                                ChoiceChip(
                                    key: Key(
                                        'visual-tab-${entry.key == 'pe_river' ? 'pe-river' : entry.key}'),
                                    label: Text(entry.value),
                                    selected: selectedVisual == entry.key,
                                    onSelected: (_) => entry.key == 'pe_river'
                                        ? openPeRiver()
                                        : openVisual(entry.key)),
                            ]),
                            const SizedBox(height: 12),
                          ],
                          if (section == 'overview' ||
                              section == 'technical') ...[
                            fvSectionTitle(context, '價格與量能'),
                            if (section == 'technical')
                              Row(
                                children: [
                                  const Icon(Icons.candlestick_chart_outlined,
                                      color: fvTeal, size: 20),
                                  const SizedBox(width: 8),
                                  Expanded(
                                    child: Wrap(
                                      spacing: 6,
                                      children: [
                                        for (final period in const [
                                          22,
                                          66,
                                          132,
                                          264
                                        ])
                                          ChoiceChip(
                                            label: Text(const {
                                              22: '近1月',
                                              66: '近3月',
                                              132: '近6月',
                                              264: '近12月'
                                            }[period]!),
                                            selected: chartDays == period,
                                            onSelected: (_) {
                                              setState(
                                                  () => chartDays = period);
                                              if (period > 200)
                                                loadKline(force: true);
                                            },
                                          ),
                                      ],
                                    ),
                                  ),
                                  if (candleChart
                                      ? fvRows(fvMap(
                                                  values['price-$pricePeriod'])[
                                              'bars'])
                                          .isNotEmpty
                                      : fvRows(values['kline']).isNotEmpty)
                                    IconButton(
                                      key: const Key('stock-chart-expand'),
                                      tooltip: '放大圖表',
                                      onPressed: _openExpandedChart,
                                      icon: const Icon(Icons.open_in_full,
                                          color: fvTeal),
                                    ),
                                ],
                              ),
                            if (section == 'technical')
                              Wrap(spacing: 6, runSpacing: 6, children: [
                                ChoiceChip(
                                    label: const Text('收盤折線'),
                                    selected: !candleChart,
                                    onSelected: (_) =>
                                        setState(() => candleChart = false)),
                                for (final entry in const {
                                  'day': '日 K',
                                  'week': '週 K',
                                  'month': '月 K'
                                }.entries)
                                  ChoiceChip(
                                      key: Key('stock-period-${entry.key}'),
                                      label: Text(entry.value),
                                      selected: candleChart &&
                                          pricePeriod == entry.key,
                                      onSelected: (_) {
                                        setState(() {
                                          candleChart = true;
                                          pricePeriod = entry.key;
                                        });
                                        loadPriceSeries(entry.key);
                                      }),
                                FilterChip(
                                    key: const Key('stock-chart-kd-filter'),
                                    label: const Text('KD(9,3)'),
                                    selected: techIndicator == 'kd',
                                    onSelected: (val) => setState(() =>
                                        techIndicator = val ? 'kd' : 'none')),
                                FilterChip(
                                    key: const Key('stock-chart-macd-filter'),
                                    label: const Text('MACD'),
                                    selected: techIndicator == 'macd',
                                    onSelected: (val) => setState(() =>
                                        techIndicator = val ? 'macd' : 'none')),
                                FilterChip(
                                    key: const Key('stock-chart-rsi-filter'),
                                    label: const Text('RSI'),
                                    selected: techIndicator == 'rsi',
                                    onSelected: (val) => setState(() =>
                                        techIndicator = val ? 'rsi' : 'none')),
                              ]),
                            if (section == 'technical' && candleChart) ...[
                              if (loadingVisual
                                      .contains('price-$pricePeriod') &&
                                  !values.containsKey('price-$pricePeriod'))
                                fvBoundedState('K 線載入中')
                              else if (errors.contains('price-$pricePeriod'))
                                fvPanel(
                                    child: Column(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.start,
                                        children: [
                                      const Text('K 線更新失敗；已載入資料保留供參考'),
                                      TextButton(
                                          onPressed: () => loadPriceSeries(
                                              pricePeriod,
                                              force: true),
                                          child: const Text('重試 K 線')),
                                      if (values
                                          .containsKey('price-$pricePeriod'))
                                        FvPeriodKChart(
                                            payload: fvMap(
                                                values['price-$pricePeriod']),
                                            maxBars: chartDays,
                                            showKd: showKd,
                                            indicator: techIndicator),
                                    ]))
                              else
                                FvPeriodKChart(
                                    payload:
                                        fvMap(values['price-$pricePeriod']),
                                    maxBars: chartDays,
                                    showKd: showKd,
                                    indicator: techIndicator),
                            ] else ...[
                              if (klineLoading &&
                                  fvRows(values['kline']).isEmpty)
                                fvBoundedState('價格圖載入中；其餘個股資訊可先查看',
                                    icon: Icons.show_chart)
                              else if (errors.contains('kline') &&
                                  fvRows(values['kline']).isEmpty)
                                fvPanel(
                                    child: Row(children: [
                                  const Expanded(child: Text('價格圖暫時無法使用')),
                                  TextButton(
                                      onPressed: () => loadKline(force: true),
                                      child: const Text('重試')),
                                ]))
                              else if (fvRows(values['kline']).isEmpty)
                                fvBoundedState('尚無可繪製的正式行情，不顯示示意圖')
                              else ...[
                                FvKlineChart(
                                    rows: fvRows(values['kline']),
                                    maxPoints:
                                        section == 'overview' ? 66 : chartDays,
                                    candlesticks: false,
                                    showKd: section == 'technical' && showKd),
                                if (errors.contains('kline'))
                                  const Text('行情更新失敗，保留上次有效圖表',
                                      style: TextStyle(
                                          color: fvMuted, fontSize: 11)),
                              ],
                            ],
                          ],
                          if (selectedVisual != null) ...[
                            if (const {
                              'pe',
                              'pb',
                              'yield',
                              'foreign',
                              'investment_trust',
                              'dealer',
                              'revenue',
                              'eps',
                              'margin_balance',
                              'margin_short_balance',
                              'sbl_short_balance',
                              'day_trade_shares',
                            }.contains(selectedVisual)) ...[
                              if (loadingVisual
                                  .contains('visual-$selectedVisual'))
                                fvBoundedState('圖表載入中；其餘資訊可繼續使用',
                                    icon: Icons.query_stats)
                              else if (errors
                                  .contains('visual-$selectedVisual'))
                                fvPanel(
                                    child: Row(children: [
                                  const Expanded(child: Text('圖表讀取失敗')),
                                  TextButton(
                                      onPressed: () =>
                                          openVisual(selectedVisual!),
                                      child: const Text('重試')),
                                ]))
                              else
                                Builder(builder: (context) {
                                  final result =
                                      fvMap(values['visual-$selectedVisual']);
                                  final points = fvRows(result['points']);
                                  final label = const {
                                    'pe': '本益比',
                                    'pb': '股價淨值比',
                                    'yield': '殖利率',
                                    'foreign': '外資買賣超',
                                    'investment_trust': '投信買賣超',
                                    'dealer': '自營商買賣超',
                                    'revenue': '月營收',
                                    'eps': '單季 EPS',
                                    'margin_balance': '融資餘額',
                                    'margin_short_balance': '融券餘額',
                                    'sbl_short_balance': '借券賣出',
                                    'day_trade_shares': '當沖量',
                                  }[selectedVisual]!;
                                  final usable = points
                                      .map(fvMap)
                                      .where((point) =>
                                          fvChartNumber(point['value']) != null)
                                      .toList();
                                  if (selectedVisual == 'eps' &&
                                      _usableVisualSeriesPoints(result) == 1 &&
                                      usable.isNotEmpty) {
                                    // A genuine single-quarter EPS has value even without an
                                    // eligible historical four-quarter/TTM trend.
                                    final latest = usable.last;
                                    final year =
                                        fvText(latest['date']).substring(0, 4);
                                    return fvPanel(
                                        child: Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.start,
                                      children: [
                                        Text('已發布單季 EPS · $year',
                                            style: const TextStyle(
                                                fontWeight: FontWeight.w800,
                                                color: fvInk)),
                                        const SizedBox(height: 6),
                                        Text(
                                            '${fvText(latest['value'])} 元／股 · ${fvText(latest['date'])}',
                                            style:
                                                const TextStyle(color: fvInk)),
                                        const SizedBox(height: 5),
                                        const Text('目前只有單季合格資料；不推算四季 EPS／TTM。',
                                            style: TextStyle(
                                                color: fvMuted, fontSize: 12)),
                                      ],
                                    ));
                                  }
                                  if (_usableVisualSeriesPoints(result) < 2) {
                                    return Column(children: [
                                      fvBoundedState(
                                          '歷史資料不足：${fvText(result['missing_reason'], missing: '尚未就緒')}'),
                                      if (selectedVisual == 'pe' ||
                                          selectedVisual == 'pb')
                                        _twoYearValuationCard(result, label),
                                    ]);
                                  }
                                  if (selectedVisual == 'revenue' ||
                                      selectedVisual == 'eps') {
                                    final monthlyClose = fvMonthlyCloseMap(
                                        fvRows(fvMap(
                                            values['price-month'])['bars']));
                                    return Column(
                                        crossAxisAlignment:
                                            CrossAxisAlignment.start,
                                        children: [
                                          Text(
                                              '資料日 ${fvText(result['data_as_of'])} · ${fvText(result['data_status'])}',
                                              style: const TextStyle(
                                                  color: fvMuted,
                                                  fontSize: 11)),
                                          if (selectedVisual == 'revenue')
                                            FvRevenueChart(
                                                points: points,
                                                monthlyClose: monthlyClose)
                                          else
                                            FvEpsChart(
                                                points: points,
                                                monthlyClose: monthlyClose),
                                          if (loadingVisual
                                              .contains('price-month'))
                                            const Text('月底股價載入中'),
                                          if (errors.contains('price-month'))
                                            TextButton(
                                                onPressed: () =>
                                                    loadPriceSeries('month',
                                                        force: true),
                                                child: const Text(
                                                    '月底股價未更新，重試；營收與 EPS 仍可閱讀')),
                                          Text(
                                              '來源：${fvRows(result['source_ids']).join('、')}',
                                              style: const TextStyle(
                                                  color: fvMuted,
                                                  fontSize: 11)),
                                        ]);
                                  }
                                  return Column(children: [
                                    Row(children: [
                                      Expanded(
                                          child: Text(
                                              '資料日 ${fvText(result['data_as_of'])} · ${fvText(result['data_status'])}',
                                              style: const TextStyle(
                                                  color: fvMuted,
                                                  fontSize: 11))),
                                      IconButton(
                                          key: const Key(
                                              'valuation-chart-expand'),
                                          tooltip: '放大估值圖',
                                          onPressed: () =>
                                              expandVisual(result, label),
                                          icon: const Icon(Icons.open_in_full,
                                              color: fvTeal)),
                                    ]),
                                    FvVisualSeriesChart(
                                        rows: points,
                                        label: label,
                                        unit: fvText(result['unit']),
                                        dailyTable: !const {'revenue', 'eps'}
                                            .contains(selectedVisual),
                                        tableSummary:
                                            _visualTableSummary(selectedVisual),
                                        bars: const {
                                          'foreign',
                                          'investment_trust',
                                          'dealer',
                                          'revenue',
                                          'eps',
                                          'day_trade_shares',
                                        }.contains(selectedVisual)),
                                    Text(
                                        '來源：${fvRows(result['source_ids']).join('、')}',
                                        style: const TextStyle(
                                            color: fvMuted, fontSize: 11)),
                                    if (selectedVisual == 'pe' ||
                                        selectedVisual == 'pb')
                                      _twoYearValuationCard(result, label),
                                  ]);
                                }),
                            ] else if (selectedVisual == 'pe_river') ...[
                              if ((klineLoading &&
                                      fvRows(values['kline']).isEmpty) ||
                                  loadingVisual.contains('visual-eps'))
                                fvBoundedState('本益比估值河流圖載入中...',
                                    icon: Icons.waves)
                              else if (errors.contains('kline') &&
                                  fvRows(values['kline']).isEmpty)
                                fvPanel(
                                    child: Row(children: [
                                  const Expanded(child: Text('價格資料讀取失敗')),
                                  TextButton(
                                      onPressed: () => openPeRiver(),
                                      child: const Text('重試')),
                                ]))
                              else if (errors.contains('visual-eps') &&
                                  fvRows(fvMap(values['visual-eps'])['points'])
                                      .isEmpty)
                                fvPanel(
                                    child: Row(children: [
                                  const Expanded(child: Text('EPS 資料讀取失敗')),
                                  TextButton(
                                      onPressed: () => openPeRiver(),
                                      child: const Text('重試')),
                                ]))
                              else
                                FvPeRiverChart(
                                  klineRows: fvRows(values['kline']),
                                  epsRows: fvRows(
                                      fvMap(values['visual-eps'])['points']),
                                ),
                            ] else
                              fvBoundedState('尚無通過期別、來源和可比性驗證的歷史序列。'),
                          ],
                          if (nonEquity)
                            const Padding(
                              padding: EdgeInsets.only(top: 8),
                              child: Text('非普通股僅保留價格與本人持股；不開放公司財報、法人及估值圖表。',
                                  style:
                                      TextStyle(color: fvMuted, fontSize: 11)),
                            ),
                          if (section == 'overview' && !nonEquity) ...[
                            if (fvMap(detailV2['company_profile']).isNotEmpty)
                              FvCompanyProfileCard(
                                profile: fvMap(detailV2['company_profile']),
                                latestClose: latestCloseNum,
                              ),
                            if (fvMap(detailV2['attributes_v1']).isNotEmpty)
                              FvAttributesCard(
                                attributes: fvMap(detailV2['attributes_v1']),
                              ),
                            if (fvMap(detailV2['bull_bear_v1']).isNotEmpty)
                              FvBullBearCard(
                                bullBear: fvMap(detailV2['bull_bear_v1']),
                              ),
                          ],
                          if (section == 'fundamentals' && !nonEquity) ...[
                            if (fvMap(detailV2['financial_ratios_v1']).isNotEmpty)
                              FvFinancialRatiosCard(
                                ratios: fvMap(detailV2['financial_ratios_v1']),
                              ),
                            if (fvMap(detailV2['investor_conferences_v1']).isNotEmpty)
                              FvInvestorConferenceCard(
                                conferences: fvMap(detailV2['investor_conferences_v1']),
                              ),
                          ],
                          if (section == 'valuation' && !nonEquity) ...[
                            if (fvMap(detailV2['peer_pe']).isNotEmpty)
                              FvPeerPeCard(peerPe: fvMap(detailV2['peer_pe'])),
                          ],
                          if (section == 'chips' && !nonEquity) ...[
                            if (fvMap(detailV2['tdcc_chips_v1']).isNotEmpty)
                              FvTdccChipsCard(
                                tdcc: fvMap(detailV2['tdcc_chips_v1']),
                              ),
                          ],
                          if (section == 'overview') ...[
                            TextButton.icon(
                                key: const Key('stock-open-technical'),
                                onPressed: () => openSection('technical'),
                                icon: const Icon(Icons.candlestick_chart),
                                label: const Text('查看完整技術圖表')),
                            TextButton.icon(
                                onPressed: () => openSection('research'),
                                icon: const Icon(Icons.insights),
                                label: const Text('查看模型走勢與預測對照')),
                          ],
                          if (section == 'research') ...[
                            ExpansionTile(
                              tilePadding:
                                  const EdgeInsets.symmetric(horizontal: 4),
                              title: const Text(
                                '證據與來源',
                                style: TextStyle(
                                    color: fvInk, fontWeight: FontWeight.w800),
                              ),
                              children: [
                                if (evidence.isEmpty)
                                  fvBoundedState('證據與來源尚未就緒')
                                else
                                  fvPanel(
                                    child: Column(
                                      crossAxisAlignment:
                                          CrossAxisAlignment.start,
                                      children: [
                                        for (final entry in evidence.entries)
                                          Padding(
                                            padding: const EdgeInsets.only(
                                                bottom: 6),
                                            child: Text(
                                              '${entry.key}：${fvText(entry.value)}',
                                              style: const TextStyle(
                                                color: fvMuted,
                                                fontSize: 12,
                                              ),
                                            ),
                                          ),
                                      ],
                                    ),
                                  ),
                              ],
                            ),
                            if (!nonEquity) ...[
                              fvSectionTitle(context, '分析與報告'),
                              FinalAnalysisPanel(widget.api, widget.symbol,
                                  key: ValueKey(
                                      'model-research-${widget.symbol}')),
                            ],
                          ],
                          const SizedBox(height: 14),
                          const Text(
                            '本頁提供研究資訊，不構成投資建議。資料可能不完整、過期或暫時無法取得，請以標示的資料日期與來源為準。',
                            style: TextStyle(
                                color: fvMuted, fontSize: 12, height: 1.45),
                          ),
                          const SizedBox(height: 24),
                        ],
                      ),
                    )))),
      ]),
    );
  }
}
