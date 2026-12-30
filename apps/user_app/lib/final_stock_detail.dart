import 'dart:async';

import 'package:flutter/material.dart';

import 'final_charts.dart'
    show FvPbRiverChart, FvPeRiverChart, FvYieldRiverChart, fvChartNumber;
import 'final_perf.dart';
import 'final_stock_detail_v2.dart';
import 'final_stock_fundamentals.dart';
import 'final_visual_common.dart';
import 'final_visual_series.dart';
import 'main.dart' as legacy;
import 'stock_detail_sections.dart';
import 'stock_order_book.dart';
import 'stock_overview_cache.dart';
import 'stock_technical_summary.dart';

int _usableVisualSeriesPoints(Map<String, dynamic> series) {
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
          style: const TextStyle(fontWeight: FontWeight.w800, color: fvInk),
        ),
        const SizedBox(height: 6),
        Text(
          '實際 $since ～ $until · $months 個月份、$count 個有效日',
          style: const TextStyle(color: fvMuted, fontSize: 12),
        ),
        if (ready) ...[
          const SizedBox(height: 7),
          Text(
            '低 ${fvText(profile['min'])} · P25 ${fvText(profile['quartile_25'])} · '
            '中位 ${fvText(profile['median'])} · P75 ${fvText(profile['quartile_75'])} · 高 ${fvText(profile['max'])}',
            style: const TextStyle(fontSize: 12, color: fvInk),
          ),
          if (rank != null) ...[
            const SizedBox(height: 6),
            LinearProgressIndicator(value: (rank / 100).clamp(0.0, 1.0)),
            Text(
              '最新 ${fvText(profile['latest_value'])} 倍 · 兩年歷史分位 ${rank.toStringAsFixed(1)}%',
              style: const TextStyle(color: fvMuted, fontSize: 12),
            ),
          ],
          if (monthly.length >= 2) ...[
            const SizedBox(height: 8),
            FvVisualSeriesChart(
              rows: monthly,
              label: '$label 每月實際中位數',
              unit: 'times',
              height: 164,
            ),
          ],
        ] else ...[
          const SizedBox(height: 5),
          const Text(
            '官方有效歷史不足，暫不發布兩年分位；短期 PE/PB 仍可閱讀。',
            style: TextStyle(color: fvMuted, fontSize: 12),
          ),
        ],
        const SizedBox(height: 4),
        const Text(
          '來源：TWSE 官方歷史估值；事後回溯分布，非當時可得的 PIT 回測。',
          style: TextStyle(color: fvMuted, fontSize: 11),
        ),
      ],
    ),
  );
}

class FinalStockDetailPage extends StatefulWidget {
  const FinalStockDetailPage({
    required this.api,
    required this.symbol,
    super.key,
  });

  final legacy.Api api;
  final String symbol;

  @override
  State<FinalStockDetailPage> createState() => _FinalStockDetailPageState();
}

class _FinalStockDetailPageState extends State<FinalStockDetailPage>
    with WidgetsBindingObserver {
  final values = <String, dynamic>{};
  final errors = <String>{};
  final loadingVisual = <String>{};
  final scrollController = ScrollController();

  Timer? quoteTimer;
  bool foreground = true;
  bool loading = true;
  bool holdingsLoading = false;
  bool klineLoading = false;
  bool klineRequested = false;
  int klineGeneration = 0;
  int primaryGeneration = 0;
  int requestEpoch = 0;
  Object? _cachedDailySource;
  List<StockDailyBar> _cachedDailyBars = const [];
  List<StockDailyBar>? _cachedSummaryBars;
  StockTechnicalSummary? _cachedDailySummary;
  final _cachedPeriodSources = <String, Object?>{};
  final _cachedPeriodBars = <String, List<StockDailyBar>>{};
  final requestVersions = <String, int>{};

  // 單層 8 分頁（2026-12-25 核定版）：summary（預設）｜intraday｜kline｜safety｜chips_valuation｜dividend｜financials｜profile
  String section = 'summary';
  // 籌碼估值與財報子切換
  String chipsValMode = 'chips'; // chips | valuation
  String finMode = 'revenue'; // revenue | eps
  String subTab = 'revenue_eps';
  String pricePeriod = 'day';
  int windowBars = 60;
  String? selectedVisual;

  // 盤中分鐘走勢／買賣五檔按需狀態
  Future<dynamic>? _intradayFuture;
  bool _intradayBlocked = false;
  int _intradaySubView = 0; // 0: 分鐘走勢, 1: 買賣五檔
  Future<dynamic>? _orderBookFuture;
  final Set<String> _backfillAttempts = <String>{};
  final Set<String> _backfillInFlight = <String>{};
  String? _backfillStatus;
  DateTime? _manualBackfillAt;

  // 自選清單切換
  bool _watchlistBusy = false;
  bool _watchlistChanged = false;

  bool get marketHours {
    final taipei = DateTime.now().toUtc().add(const Duration(hours: 8));
    final minutes = taipei.hour * 60 + taipei.minute;
    return taipei.weekday <= 5 && minutes >= 540 && minutes < 810;
  }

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
          final kind = error is TimeoutException
              ? 'timeout'
              : error is FormatException
                  ? 'invalid_response'
                  : 'request_failed';
          debugPrint(
            'stock_chart_read_failed symbol=$requestedSymbol '
            'kind=$kind elapsed_ms=${stopwatch.elapsedMilliseconds}',
          );
        }
        setState(() => errors.add(key));
      }
      return null;
    }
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
      _watchlistBusy = false;
      _watchlistChanged = false;
      _intradayFuture = null;
      _intradayBlocked = false;
      _intradaySubView = 0;
      _orderBookFuture = null;
      _backfillAttempts.clear();
      _backfillInFlight.clear();
      _backfillStatus = null;
      _manualBackfillAt = null;
      requestEpoch++;
      requestVersions.clear();
      values.clear();
      errors.clear();
      klineRequested = false;
      klineLoading = false;
      section = 'summary';
      chipsValMode = 'chips';
      finMode = 'revenue';
      subTab = 'revenue_eps';
      pricePeriod = 'day';
      windowBars = 60;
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
      quoteTimer = Timer.periodic(const Duration(seconds: 15), (_) {
        if (!foreground ||
            !marketHours ||
            !(ModalRoute.of(context)?.isCurrent ?? true)) {
          quoteTimer?.cancel();
        } else {
          safe(
            'header',
            '/api/v1/public/stock-header/${Uri.encodeComponent(widget.symbol)}',
          );
          if (_isHeld) {
            safe('quotes', '/api/v1/me/portfolio/quotes');
          }
          if (section == 'intraday' && _canViewIntraday) {
            _refreshIntradayPoints();
          }
        }
      });
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    foreground = state == AppLifecycleState.resumed;
    if (foreground) {
      if (ModalRoute.of(context)?.isCurrent ?? true) {
        safe(
          'header',
          '/api/v1/public/stock-header/${Uri.encodeComponent(widget.symbol)}',
        );
        if (_isHeld) {
          safe('quotes', '/api/v1/me/portfolio/quotes');
        }
        if (section == 'intraday' && _canViewIntraday) {
          _refreshIntradayPoints();
          _requestBackfill();
        }
      }
      _startQuoteTimer();
    } else {
      quoteTimer?.cancel();
    }
  }

  @override
  void dispose() {
    quoteTimer?.cancel();
    scrollController.dispose();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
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

  bool get _isHeld =>
      positions.isNotEmpty || fvMap(values['context'])['held'] == true;

  bool get _isWatched => fvMap(values['context'])['watched'] == true;

  bool get _canViewIntraday {
    final ctx = fvMap(values['context']);
    if (ctx.containsKey('can_view_intraday')) {
      return ctx['can_view_intraday'] == true || _isHeld || _isWatched;
    }
    return !_intradayBlocked;
  }

  bool get _nonEquity {
    final kind =
        fvText(fvMap(values['header'])['instrument_kind'], missing: '')
            .toUpperCase();
    return kind.isNotEmpty
        ? !const {'COMMON_STOCK', 'STOCK', 'EQUITY'}.contains(kind)
        : widget.symbol.startsWith('0') &&
            widget.symbol.length >= 5 &&
            widget.symbol.length <= 7;
  }

  List<StockDailyBar> get _dailyBars {
    final priceDayRaw = values['price-day'];
    final fromPriceDay = fvRows(fvMap(priceDayRaw)['bars']);
    final source = fromPriceDay.isNotEmpty ? priceDayRaw : values['kline'];
    if (identical(source, _cachedDailySource)) return _cachedDailyBars;
    _cachedDailySource = source;
    _cachedDailyBars = fromPriceDay.isNotEmpty
        ? parseStockBars(fromPriceDay)
        : parseStockBars(fvRows(values['kline']));
    return _cachedDailyBars;
  }

  StockTechnicalSummary get _dailySummary {
    final bars = _dailyBars;
    if (identical(bars, _cachedSummaryBars) && _cachedDailySummary != null) {
      return _cachedDailySummary!;
    }
    _cachedSummaryBars = bars;
    _cachedDailySummary = computeStockTechnicalSummary(bars);
    return _cachedDailySummary!;
  }

  List<StockDailyBar> _barsForPeriod(String period) {
    if (period == 'day') return _dailyBars;
    final raw = values['price-$period'];
    if (identical(raw, _cachedPeriodSources[period]) &&
        _cachedPeriodBars.containsKey(period)) {
      return _cachedPeriodBars[period]!;
    }
    _cachedPeriodSources[period] = raw;
    final parsed = parseStockBars(fvRows(fvMap(raw)['bars']));
    _cachedPeriodBars[period] = parsed;
    return parsed;
  }

  void _applyOverviewPayload(Map<String, dynamic> overview) {
    if (overview['header'] is Map) {
      values['header'] = fvMap(overview['header']);
      errors.remove('header');
    }
    if (overview['detail_v2'] is Map) {
      values['detail-v2'] = fvMap(overview['detail_v2']);
      errors.remove('detail-v2');
    }
    if (overview['price_day'] is Map) {
      values['price-day'] = fvMap(overview['price_day']);
      errors.remove('price-day');
      klineRequested = true;
      klineLoading = false;
    }
    if (overview['dividends_v1'] is Map) {
      values['dividends-v1'] = fvMap(overview['dividends_v1']);
    }
    if (overview['safety_v1'] is Map) {
      values['safety-v1'] = fvMap(overview['safety_v1']);
    }
    if (overview['valuation_v1'] is Map) {
      values['valuation-v1'] = fvMap(overview['valuation_v1']);
    }
    if (overview['etf_profile_v1'] is Map) {
      values['etf-profile-v1'] = fvMap(overview['etf_profile_v1']);
    }
  }

  Future<void> loadPrimary({bool force = false}) async {
    final generation = ++primaryGeneration;
    final epoch = requestEpoch;
    final requestedSymbol = widget.symbol;
    final enc = Uri.encodeComponent(requestedSymbol);
    final stopwatch = Stopwatch()..start();

    if (!force) {
      final cached = StockOverviewCache.get(widget.api, requestedSymbol);
      if (cached != null) {
        if (mounted) {
          setState(() {
            _applyOverviewPayload(cached);
            loading = false;
          });
        }
        unawaited(safe('context', '/api/v1/me/stocks/$enc/context'));
        unawaited(loadHoldings());
        return;
      }
    } else {
      StockOverviewCache.invalidate(widget.api, requestedSymbol);
    }

    if (mounted) setState(() => loading = true);
    unawaited(safe('context', '/api/v1/me/stocks/$enc/context'));
    unawaited(loadHoldings());
    try {
      // Single aggregated overview call replaces 7 parallel fan-out requests.
      final res = await widget.api
          .get('/api/v1/public/stocks/$enc/overview')
          .timeout(const Duration(seconds: 9));
      if (mounted &&
          epoch == requestEpoch &&
          widget.symbol == requestedSymbol &&
          res is Map &&
          res['schema_version'] == 'stock-overview.v1') {
        final overview = fvMap(res);
        StockOverviewCache.put(widget.api, requestedSymbol, overview);
        setState(() {
          _applyOverviewPayload(overview);
          loading = false;
        });
        stopwatch.stop();
        FinalPerf.recordCore('stock-detail', stopwatch.elapsed);
        return;
      }
    } catch (_) {
      // Fall back to legacy routes when connected to an older API revision.
    }
    if (!mounted || epoch != requestEpoch || widget.symbol != requestedSymbol) {
      return;
    }
    try {
      unawaited(safe('detail-v2', '/api/v1/public/stocks/$enc/detail-v2'));
      unawaited(loadKline());
      await safe('header', '/api/v1/public/stock-header/$enc');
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
    if (mounted) {
      setState(() => holdingsLoading = true);
    } else {
      holdingsLoading = true;
    }
    try {
      final snapshot = await safe('quotes', '/api/v1/me/portfolio/snapshot');
      if (!mounted || epoch != requestEpoch) return;
      if (snapshot is Map && snapshot['positions'] is List) return;
      await Future.wait([
        safe('quotes', '/api/v1/me/portfolio/quotes'),
        safe('positions', '/api/v1/me/journal/positions'),
      ]);
    } finally {
      if (mounted && epoch == requestEpoch) {
        setState(() => holdingsLoading = false);
      }
    }
  }

  Future<void> loadKline({bool force = false}) async {
    final requestedSymbol = widget.symbol;
    final epoch = requestEpoch;
    if (klineRequested && !force) return;
    if (!mounted) return;
    final generation = ++klineGeneration;
    final enc = Uri.encodeComponent(requestedSymbol);
    setState(() {
      klineRequested = true;
      klineLoading = true;
    });
    final priceDay = await safe(
      'price-day',
      '/api/v1/public/stocks/$enc/price-series?period=day&limit=300',
    );
    if (!mounted ||
        generation != klineGeneration ||
        epoch != requestEpoch ||
        requestedSymbol != widget.symbol) {
      return;
    }
    final priceBars = fvRows(fvMap(priceDay)['bars']);
    if (priceBars.isEmpty) {
      // Fallback to /public/kline for older backends or partial serving projections.
      await safe('kline', '/api/v1/public/kline/$enc');
    }
    if (mounted &&
        generation == klineGeneration &&
        epoch == requestEpoch &&
        requestedSymbol == widget.symbol) {
      setState(() => klineLoading = false);
    }
  }

  Future<void> loadPriceSeries(String period, {bool force = false}) async {
    final key = 'price-$period';
    if (loadingVisual.contains(key) ||
        (!force && values.containsKey(key) && !errors.contains(key))) {
      return;
    }
    final epoch = requestEpoch;
    setState(() => loadingVisual.add(key));
    await safe(
      key,
      '/api/v1/public/stocks/${Uri.encodeComponent(widget.symbol)}/price-series?period=$period&limit=300',
    );
    if (mounted && epoch == requestEpoch) {
      setState(() => loadingVisual.remove(key));
    }
  }

  void _refreshIntradayPoints() {
    final symbol = widget.symbol;
    final enc = Uri.encodeComponent(symbol);
    final future = widget.api
        .get('/api/v1/me/stocks/$enc/intraday')
        .timeout(const Duration(seconds: 15))
        .then((res) {
      if (mounted && widget.symbol == symbol && _intradayBlocked) {
        setState(() => _intradayBlocked = false);
      }
      return res;
    }).catchError((Object err) {
      final text = err.toString();
      if (text.contains('404') || text.contains('未持有或未關注')) {
        if (mounted && widget.symbol == symbol) {
          setState(() => _intradayBlocked = true);
        }
      }
      throw err;
    });
    setState(() {
      _intradayFuture = future;
    });
  }

  void _loadOrderBook() {
    final enc = Uri.encodeComponent(widget.symbol);
    setState(() {
      _orderBookFuture = widget.api
          .get('/api/v1/me/portfolio/order-book?symbol=$enc')
          .timeout(const Duration(seconds: 15));
    });
  }

  void _requestBackfill({bool manual = false}) {
    if (!foreground || section != 'intraday' || !_canViewIntraday) return;
    final now = DateTime.now().toUtc().add(const Duration(hours: 8));
    final minute = now.hour * 60 + now.minute;
    if (now.weekday > DateTime.friday || minute < 560) return;
    final slot = ((minute - 540) ~/ 30).clamp(0, 9);
    final key = '${now.year}-${now.month}-${now.day}/${widget.symbol}/$slot';
    if (_backfillInFlight.contains(widget.symbol)) return;
    if (manual) {
      final local = DateTime.now();
      if (_manualBackfillAt != null &&
          local.difference(_manualBackfillAt!) < const Duration(minutes: 5)) {
        return;
      }
      _manualBackfillAt = local;
    } else if (!_backfillAttempts.add(key)) {
      return;
    }
    unawaited(_backfill(widget.symbol));
  }

  Future<void> _backfill(String symbol) async {
    _backfillInFlight.add(symbol);
    try {
      final result = fvMap(
        await widget.api
            .post('/api/v1/me/market/minute-backfill', {'symbol': symbol})
            .timeout(const Duration(seconds: 26)),
      );
      if (!mounted || widget.symbol != symbol || section != 'intraday') return;
      setState(() {
        _backfillStatus = fvText(result['status'], missing: 'unavailable');
      });
      _refreshIntradayPoints();
    } catch (_) {
      if (mounted && widget.symbol == symbol) {
        setState(() => _backfillStatus = 'unavailable');
      }
    } finally {
      _backfillInFlight.remove(symbol);
      if (mounted && widget.symbol == symbol && section == 'intraday') {
        setState(() {});
      }
    }
  }

  void openSection(String next) {
    setState(() {
      section = next;
      if (next == 'chips_valuation' && !_nonEquity) {
        if (chipsValMode == 'valuation') {
          _activateSubTab('valuation');
        } else {
          _activateSubTab('chips');
        }
      } else if (next == 'financials' && !_nonEquity) {
        subTab = 'revenue_eps';
        selectedVisual = finMode;
        unawaited(openVisual(finMode, setVisual: false));
      }
    });
    if (next == 'intraday') {
      final ctx = fvMap(values['context']);
      if (ctx.containsKey('can_view_intraday') && !_canViewIntraday) {
        setState(() => _intradayBlocked = true);
      } else {
        _refreshIntradayPoints();
        _requestBackfill();
      }
      if (_isHeld && _intradaySubView == 1 && _orderBookFuture == null) {
        _loadOrderBook();
      }
    }
    if (scrollController.hasClients) scrollController.jumpTo(0);
  }

  void _openAiAssistant(String name) {
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (_) => FvAiAssistantSheet(
        api: widget.api,
        symbol: widget.symbol,
        stockName: name,
        safety: fvMap(values['safety-v1']),
        dividends: fvMap(values['dividends-v1']),
        header: fvMap(values['header']),
      ),
    );
  }

  void _activateSubTab(String next) {
    subTab = next;
    switch (next) {
      case 'revenue_eps':
        selectedVisual = const {'revenue', 'eps'}.contains(selectedVisual)
            ? selectedVisual
            : 'revenue';
        unawaited(openVisual(selectedVisual!, setVisual: false));
      case 'valuation':
        selectedVisual =
            const {'pe_river', 'pb_river', 'yield_river', 'pe', 'pb', 'yield'}
                    .contains(selectedVisual)
                ? selectedVisual
                : 'pe_river';
        if (selectedVisual == 'pe_river') {
          unawaited(openPeRiver());
        } else if (selectedVisual == 'pb_river') {
          unawaited(openPbRiver());
        } else if (selectedVisual == 'yield_river') {
          unawaited(openYieldRiver());
        } else {
          unawaited(openVisual(selectedVisual!, setVisual: false));
        }
      case 'chips':
        selectedVisual = const {
          'foreign',
          'investment_trust',
          'dealer',
          'margin_balance',
          'margin_short_balance',
          'sbl_short_balance',
          'day_trade_shares',
        }.contains(selectedVisual)
            ? selectedVisual
            : 'foreign';
        unawaited(openVisual(selectedVisual!, setVisual: false));
      default:
        selectedVisual = null;
    }
  }

  Future<void> openPeRiver() async {
    setState(() => selectedVisual = 'pe_river');
    if (_dailyBars.length < 100) {
      unawaited(loadKline(force: false));
    }
    await openVisual('eps', setVisual: false);
  }

  Future<void> openPbRiver() async {
    setState(() => selectedVisual = 'pb_river');
    if (_dailyBars.length < 100) {
      unawaited(loadKline(force: false));
    }
    final finRatios = fvMap(fvMap(values['detail-v2'])['financial_ratios_v1']);
    if (fvRows(finRatios['quarters']).isEmpty) {
      await openVisual('pb', setVisual: false);
    }
  }

  Future<void> openYieldRiver() async {
    setState(() => selectedVisual = 'yield_river');
    if (_dailyBars.length < 100) {
      unawaited(loadKline(force: false));
    }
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
    }.contains(metric)) {
      return;
    }
    final key = 'visual-$metric';
    if ((values.containsKey(key) && !errors.contains(key)) ||
        loadingVisual.contains(key)) {
      return;
    }
    setState(() => loadingVisual.add(key));
    final symbol = widget.symbol;
    final epoch = requestEpoch;
    await safe(
      key,
      '/api/v1/public/stocks/${Uri.encodeComponent(symbol)}/visual-series?metric=$metric&limit=120',
    );
    if (mounted && epoch == requestEpoch && widget.symbol == symbol) {
      setState(() => loadingVisual.remove(key));
    }
  }

  void _openExpandedChart() {
    final bars = _barsForPeriod(pricePeriod);
    if (bars.isEmpty) return;
    showDialog<void>(
      context: context,
      builder: (dialogContext) => Dialog(
        insetPadding: const EdgeInsets.all(12),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: SizedBox(
            height: MediaQuery.sizeOf(dialogContext).height * .76,
            child: Column(
              children: [
                Row(
                  children: [
                    const Expanded(
                      child: Text(
                        '價格與指標 · 捏合縮放圖表',
                        style: TextStyle(color: fvInk, fontWeight: FontWeight.w800),
                      ),
                    ),
                    IconButton(
                      tooltip: '關閉圖表',
                      onPressed: () => Navigator.pop(dialogContext),
                      icon: const Icon(Icons.close),
                    ),
                  ],
                ),
                Expanded(
                  child: InteractiveViewer(
                    minScale: 1,
                    maxScale: 3,
                    child: SingleChildScrollView(
                      child: FvCleanTechnicalCard(
                        bars: bars,
                        period: pricePeriod,
                        windowBars: windowBars,
                        onPeriodChanged: (_) {},
                        onWindowChanged: (_) {},
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  void expandVisual(Map<String, dynamic> result, String label) {
    final points = fvRows(result['points']);
    if (_usableVisualSeriesPoints(result) < 2) return;
    showDialog<void>(
      context: context,
      builder: (ctx) => Dialog(
        insetPadding: const EdgeInsets.symmetric(horizontal: 12, vertical: 28),
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Row(
                children: [
                  Expanded(
                    child: Text(
                      '$label · 捏合放大',
                      style: const TextStyle(fontWeight: FontWeight.w800),
                    ),
                  ),
                  IconButton(
                    tooltip: '關閉估值圖',
                    icon: const Icon(Icons.close),
                    onPressed: () => Navigator.pop(ctx),
                  ),
                ],
              ),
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
                    dailyTable: !const {'revenue', 'eps'}.contains(selectedVisual),
                    tableSummary: _visualTableSummary(selectedVisual),
                    bars: const {
                      'foreign',
                      'investment_trust',
                      'dealer',
                      'revenue',
                      'eps',
                      'day_trade_shares',
                    }.contains(result['metric']),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _toggleWatchlist() async {
    if (_watchlistBusy) return;
    final symbol = widget.symbol;
    final wasWatched = _isWatched;
    setState(() => _watchlistBusy = true);
    try {
      if (wasWatched) {
        await widget.api
            .delete('/api/v1/me/watchlist/${Uri.encodeComponent(symbol)}');
      } else {
        await widget.api.post('/api/v1/me/watchlist', {'symbol': symbol});
      }
      if (!mounted || widget.symbol != symbol) return;
      _watchlistChanged = true;
      final nextCtx = Map<String, dynamic>.from(fvMap(values['context']));
      nextCtx['watched'] = !wasWatched;
      nextCtx['can_view_intraday'] = (!wasWatched) || _isHeld;
      setState(() {
        values['context'] = nextCtx;
        if (!wasWatched) _intradayBlocked = false;
      });
      if (!wasWatched && section == 'intraday') {
        _refreshIntradayPoints();
        _requestBackfill();
      }
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            wasWatched ? '已從自選清單移除 $symbol' : '已加入自選清單 $symbol',
          ),
        ),
      );
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(wasWatched ? '目前無法移除自選' : '目前無法加入自選'),
          ),
        );
      }
    } finally {
      if (mounted) setState(() => _watchlistBusy = false);
    }
  }

  Widget _pillBadge(
    String text, {
    required Color bg,
    required Color fg,
    Color? border,
  }) =>
      Container(
        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3.5),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(999),
          border: border == null ? null : Border.all(color: border),
        ),
        child: Text(
          text,
          style: TextStyle(
            color: fg,
            fontSize: 11.5,
            fontWeight: FontWeight.w700,
          ),
        ),
      );

  Widget _kpiTile({
    required String label,
    required String value,
    required String subtitle,
    required Color valueColor,
    required Color subtitleColor,
  }) =>
      Container(
        padding: const EdgeInsets.symmetric(horizontal: 11, vertical: 9),
        decoration: BoxDecoration(
          color: fvCleanTileBg,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              label,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(color: fvMuted, fontSize: 11.5),
            ),
            const SizedBox(height: 3),
            FittedBox(
              fit: BoxFit.scaleDown,
              alignment: Alignment.centerLeft,
              child: Text(
                value,
                maxLines: 1,
                softWrap: false,
                style: TextStyle(
                  color: valueColor,
                  fontSize: 16.5,
                  fontWeight: FontWeight.w800,
                ),
              ),
            ),
            const SizedBox(height: 2),
            Text(
              subtitle,
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: subtitleColor,
                fontSize: 11.5,
                fontWeight: FontWeight.w600,
              ),
            ),
          ],
        ),
      );

  Widget _buildCompactTopHeader({
    required String name,
    required Map<String, dynamic> header,
  }) {
    final changeNum = fvNumber(header['change']);
    final priceColor = changeNum == null ? fvInk : fvSignedColor(changeNum);
    final isLive = header['price_source'] == 'twse_mis' ||
        header['price_source'] == 'shioaji';
    final priceStatus =
        fvText(header['price_status'], missing: loading ? 'partial' : 'missing');

    return Container(
      key: const Key('stock-clean-hero'),
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
      decoration: const BoxDecoration(
        color: Colors.white,
        border: Border(bottom: BorderSide(color: fvCleanCardBorder)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: [
          Expanded(
            flex: 11,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: [
                Row(
                  children: [
                    Flexible(
                      child: Text(
                        '${widget.symbol} $name',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: fvInk,
                          fontSize: 16.5,
                          fontWeight: FontWeight.w800,
                        ),
                      ),
                    ),
                    if (priceStatus != 'available') ...[
                      const SizedBox(width: 6),
                      fvStatusPill(priceStatus),
                    ],
                  ],
                ),
                const SizedBox(height: 2),
                Text(
                  '${isLive ? '盤中最新價' : '正式收盤價'} · 行情日 ${fvText(header['trade_date'])}',
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: fvMuted, fontSize: 11),
                ),
              ],
            ),
          ),
          const SizedBox(width: 8),
          Expanded(
            flex: 10,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.end,
              mainAxisSize: MainAxisSize.min,
              children: [
                FittedBox(
                  fit: BoxFit.scaleDown,
                  alignment: Alignment.centerRight,
                  child: Text(
                    legacy.accountingNumber(
                      header['close'],
                      decimals: 2,
                      missing: '尚未取得',
                    ),
                    key: const Key('stock-price-value'),
                    style: TextStyle(
                      color: priceColor,
                      fontSize: 24,
                      fontWeight: FontWeight.w900,
                      height: 1.05,
                    ),
                  ),
                ),
                if (header['change'] != null) ...[
                  const SizedBox(height: 2),
                  FittedBox(
                    fit: BoxFit.scaleDown,
                    alignment: Alignment.centerRight,
                    child: Text(
                      '${changeNum != null && changeNum > 0 ? '▲ +' : changeNum != null && changeNum < 0 ? '▼ ' : ''}'
                      '${legacy.accountingNumber(header['change'], decimals: 2)} (${fvSignedPercent(header['change_percent'])})',
                      key: const Key('stock-price-change'),
                      style: TextStyle(
                        color: priceColor,
                        fontSize: 12.5,
                        fontWeight: FontWeight.w800,
                      ),
                    ),
                  ),
                ],
                if (errors.contains('header'))
                  const Text(
                    '報價更新失敗，顯示上次資料',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(color: fvMuted, fontSize: 10),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildSummaryTab({
    required Map<String, dynamic> position,
    required StockTechnicalSummary summary,
    required Map<String, dynamic> contextData,
    required Map<String, dynamic> detailV2,
  }) {
    final nextDiv = contextData['next_dividend'] is Map
        ? fvMap(contextData['next_dividend'])
        : null;
    final prevDiv = contextData['previous_dividend'] is Map
        ? fvMap(contextData['previous_dividend'])
        : null;
    final latestBar = summary.latestBar;

    final conf = fvMap(detailV2['investor_conferences_v1']);
    final nextConf = fvMap(conf['next_conference']);
    final nextConfDateStr = fvText(nextConf['conference_date'], missing: '');
    final nextConfDate =
        nextConfDateStr.isEmpty ? null : DateTime.tryParse(nextConfDateStr);
    final taipeiToday = DateTime.now().toUtc().add(const Duration(hours: 8));
    final confDays = nextConfDate == null
        ? null
        : DateTime(nextConfDate.year, nextConfDate.month, nextConfDate.day)
            .difference(DateTime(taipeiToday.year, taipeiToday.month, taipeiToday.day))
            .inDays;

    final safetyData = fvMap(values['safety-v1']);
    final safetyPassedBadge = safetyData['passed_count'] != null && !_nonEquity
        ? '${fvInt(safetyData['passed_count'])}/${fvInt(safetyData['total_count']) == 0 ? 7 : fvInt(safetyData['total_count'])} ${fvText(safetyData['grade'], missing: '一般')}'
        : null;

    final macd = summary.latestMacd;
    final macdOsc = macd?.osc;
    final macdDif = macd?.dif;
    final macdDea = macd?.dea;
    final kd = summary.latestKd;
    final kdK = kd?.k;
    final kdD = kd?.d;

    return Container(
      key: const Key('stock-summary-tab-view'),
      margin: const EdgeInsets.only(bottom: 10),
      padding: const EdgeInsets.all(15),
      decoration: BoxDecoration(
        color: Colors.white,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: fvCleanCardBorder),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (summary.overallBias != null ||
              summary.reversalTone != 'neutral' ||
              nextDiv != null ||
              summary.maAlignment != null ||
              summary.kdZoneLabel != null ||
              position.isNotEmpty) ...[
            Wrap(
              spacing: 5,
              runSpacing: 5,
              children: [
                if (summary.overallBias != null)
                  _pillBadge(
                    '綜合 ${summary.overallBias}',
                    bg: Colors.white,
                    fg: summary.overallBias == '偏多'
                        ? fvGain
                        : summary.overallBias == '偏空'
                            ? fvLoss
                            : fvMuted,
                    border: summary.overallBias == '偏多'
                        ? fvGain
                        : summary.overallBias == '偏空'
                            ? fvLoss
                            : fvCleanCardBorder,
                  ),
                if (summary.reversalTone != 'neutral')
                  _pillBadge(
                    '${summary.reversalTone == 'bull' ? '▲' : '▼'} ${summary.reversalLabel} (多${summary.bullConditions.length}・空${summary.bearConditions.length})',
                    bg: summary.reversalTone == 'bull'
                        ? fvBullBadgeBg
                        : fvBearBadgeBg,
                    fg: Colors.white,
                  ),
                if (nextDiv != null)
                  _pillBadge(
                    '除息 ${fmtIsoMonthDay(fvText(nextDiv['ex_date'], missing: ''))}',
                    bg: fvWarmAmberBg,
                    fg: fvWarmAmberInk,
                  ),
                if (summary.maAlignment != null)
                  _pillBadge(
                    summary.maAlignment!,
                    bg: fvCleanTileBg,
                    fg: fvInk,
                    border: fvCleanCardBorder,
                  ),
                if (summary.kdZoneLabel != null)
                  _pillBadge(
                    summary.kdZoneLabel!,
                    bg: Colors.white,
                    fg: summary.kdZoneLabel == 'KD超買區' ? fvGain : fvLoss,
                    border: summary.kdZoneLabel == 'KD超買區' ? fvGain : fvLoss,
                  ),
                if (position.isNotEmpty)
                  _pillBadge(
                    '已持有',
                    bg: fvSoft,
                    fg: fvTeal,
                  ),
              ],
            ),
            const SizedBox(height: 10),
          ],
          if (latestBar != null) ...[
            Wrap(
              spacing: 12,
              runSpacing: 4,
              children: [
                Text(
                  '開 ${legacy.accountingNumber(latestBar.open, decimals: latestBar.open >= 1000 ? 0 : 2)}',
                  style: const TextStyle(color: fvMuted, fontSize: 12, fontWeight: FontWeight.w600),
                ),
                Text(
                  '高 ${legacy.accountingNumber(latestBar.high, decimals: latestBar.high >= 1000 ? 0 : 2)}',
                  style: const TextStyle(color: fvMuted, fontSize: 12, fontWeight: FontWeight.w600),
                ),
                Text(
                  '低 ${legacy.accountingNumber(latestBar.low, decimals: latestBar.low >= 1000 ? 0 : 2)}',
                  style: const TextStyle(color: fvMuted, fontSize: 12, fontWeight: FontWeight.w600),
                ),
                Text(
                  '收 ${legacy.accountingNumber(latestBar.close, decimals: latestBar.close >= 1000 ? 0 : 2)}',
                  style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700),
                ),
              ],
            ),
            const SizedBox(height: 3),
            Text(
              '日K／技術指標基準日：${latestBar.day.toIso8601String().substring(0, 10)}',
              style: const TextStyle(color: fvMuted, fontSize: 10),
            ),
            const SizedBox(height: 10),
          ],
          if (summary.bars.isNotEmpty) ...[
            const SizedBox(height: 12),
            Column(
              key: const Key('stock-tech-kpi-grid'),
              children: [
                Row(
                  children: [
                    Expanded(
                      child: _kpiTile(
                        label: 'MACD 柱狀圖',
                        value: macdOsc == null
                            ? '資料不足'
                            : '${macdOsc > 0 ? '+' : ''}${macdOsc.toStringAsFixed(2)}',
                        subtitle: summary.macdStatusText ?? '待滿 26 日',
                        valueColor: macdOsc == null
                            ? fvMuted
                            : fvSignedColor(macdOsc),
                        subtitleColor: macdOsc == null
                            ? fvMuted
                            : fvSignedColor(macdOsc),
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: _kpiTile(
                        label: 'DIF / MACD',
                        value: (macdDif == null || macdDea == null)
                            ? '資料不足'
                            : '${macdDif.toStringAsFixed(2)} / ${macdDea.toStringAsFixed(2)}',
                        subtitle: '快線 / 訊號線',
                        valueColor: fvInk,
                        subtitleColor: fvMuted,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 8),
                Row(
                  children: [
                    Expanded(
                      child: _kpiTile(
                        label: 'KD 值',
                        value: (kdK == null || kdD == null)
                            ? '資料不足'
                            : 'K ${kdK.toStringAsFixed(1)}  D ${kdD.toStringAsFixed(1)}',
                        subtitle: summary.kdStatusText ?? '待滿 9 日',
                        valueColor: fvInk,
                        subtitleColor: kdK == null || kdD == null
                            ? fvMuted
                            : kdK > kdD
                                ? fvGain
                                : kdK < kdD
                                    ? fvLoss
                                    : fvMuted,
                      ),
                    ),
                    const SizedBox(width: 8),
                    Expanded(
                      child: _kpiTile(
                        label: '移動平均線',
                        value: summary.ma20 == null
                            ? '資料不足'
                            : 'MA20 ${legacy.accountingNumber(summary.ma20, decimals: 2)}',
                        subtitle: summary.ma60 == null
                            ? (summary.biasMa20Pct == null
                                ? 'MA60 資料不足'
                                : '乖離 ${summary.biasMa20Pct!.toStringAsFixed(1)}%')
                            : 'MA60 ${legacy.accountingNumber(summary.ma60, decimals: 2)} · 乖離 ${summary.biasMa20Pct?.toStringAsFixed(1) ?? '—'}%',
                        valueColor: fvInk,
                        subtitleColor: fvMuted,
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ],
          if (summary.rangeWindowDays >= 2) ...[
            const SizedBox(height: 12),
            KeyedSubtree(
              key: const Key('stock-range-60d-bar'),
              child: FvRange60Bar(summary: summary),
            ),
          ],
          if (fvMap(values['quotes'])['positions'] is! List &&
              values['positions'] is! List) ...[
            const Divider(height: 18, color: fvCleanCardBorder),
            Text(
              (loading || holdingsLoading) ? '持股資料載入中' : '持股資料尚未取得',
              style: const TextStyle(color: fvMuted, fontSize: 12),
            ),
          ] else if (position.isNotEmpty) ...[
            const Divider(height: 18, color: fvCleanCardBorder),
            Wrap(
              spacing: 10,
              runSpacing: 4,
              crossAxisAlignment: WrapCrossAlignment.center,
              children: [
                const Text(
                  '我的持股',
                  style: TextStyle(
                    color: fvInk,
                    fontSize: 13,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                Text(
                  '持有 ${legacy.accountingNumber(position['shares'])} 股',
                  style: const TextStyle(
                    color: fvInk,
                    fontSize: 13,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                Text(
                  '平均成本 ${legacy.accountingNumber(position['average_cost'], decimals: 2)} · 現價 ${legacy.accountingNumber(position['market_price'], decimals: 2, missing: '缺價')}',
                  style: const TextStyle(color: fvMuted, fontSize: 12),
                ),
                Text(
                  '未實現損益 ${legacy.accountingNumber(position['unrealized_pnl'], missing: '資料不足')} · ${legacy.portfolioReturnLabel(position['unrealized_return'])}',
                  key: const Key('stock-unrealized-pnl'),
                  style: TextStyle(
                    color: fvSignedColor(position['unrealized_pnl']),
                    fontSize: 12.5,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                Text(
                  '${position['valuation_date'] == null ? '報價估值' : '估值日 ${fvText(position['valuation_date'])}'} · 行情日 ${fvText(position['price_date'])}',
                  style: const TextStyle(color: fvMuted, fontSize: 11),
                ),
              ],
            ),
          ],
          if (nextDiv != null || prevDiv != null) ...[
            const Divider(height: 18, color: fvCleanCardBorder),
            Row(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Icon(Icons.event_note_outlined, color: fvWarmAmberInk, size: 17),
                const SizedBox(width: 7),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      if (nextDiv != null)
                        Text(
                          '下次除息 ${fmtIsoSlashDate(fvText(nextDiv['ex_date'], missing: ''))}'
                          '${nextDiv['days_until'] != null ? '（還有 ${nextDiv['days_until']} 天）' : ''}，'
                          '${fmtDividendSummary(nextDiv)}',
                          key: const Key('stock-next-dividend-line'),
                          style: const TextStyle(
                            color: fvInk,
                            fontSize: 13,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                      if (prevDiv != null)
                        Text(
                          '前次除息 ${fmtIsoSlashDate(fvText(prevDiv['ex_date'], missing: ''))}，'
                          '${fmtDividendSummary(prevDiv)}',
                          style: TextStyle(
                            color: nextDiv == null ? fvInk : fvMuted,
                            fontSize: nextDiv == null ? 13 : 11.5,
                            fontWeight: nextDiv == null ? FontWeight.w700 : FontWeight.w400,
                          ),
                        ),
                    ],
                  ),
                ),
              ],
            ),
          ],
          if (confDays != null && confDays >= 0) ...[
            const SizedBox(height: 8),
            Row(
              children: [
                const Icon(Icons.campaign_outlined, color: fvTeal, size: 17),
                const SizedBox(width: 7),
                Expanded(
                  child: Text(
                    '${confDays == 0 ? '今日召開法說會' : '法說會 $confDays 天後'} · $nextConfDateStr'
                    '${nextConf['conference_time'] != null ? ' ${fvText(nextConf['conference_time'])}' : ''}',
                    style: const TextStyle(
                      color: fvTeal,
                      fontSize: 12.5,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                ),
              ],
            ),
          ],
          if (safetyPassedBadge != null) ...[
            const SizedBox(height: 8),
            InkWell(
              onTap: () => openSection('safety'),
              borderRadius: BorderRadius.circular(10),
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                decoration: BoxDecoration(
                  color: fvCleanTileBg,
                  borderRadius: BorderRadius.circular(10),
                ),
                child: Row(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    const Icon(Icons.verified_user_outlined, color: fvTeal, size: 15),
                    const SizedBox(width: 6),
                    Text(
                      '安全評估：$safetyPassedBadge',
                      style: const TextStyle(color: fvInk, fontSize: 12, fontWeight: FontWeight.w700),
                    ),
                    const SizedBox(width: 4),
                    const Icon(Icons.chevron_right, color: fvMuted, size: 16),
                  ],
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildMainTabs(bool nonEquity) {
    final tabs = nonEquity
        ? const <String, String>{
            'summary': '概覽',
            'intraday': '走勢',
            'kline': 'K線',
            'dividend': '股利',
            'profile': '基本資料',
          }
        : const <String, String>{
            'summary': '概覽',
            'intraday': '走勢',
            'kline': 'K線',
            'safety': '安全評估',
            'chips_valuation': '籌碼估值',
            'dividend': '股利',
            'financials': '財報',
            'profile': '基本資料',
          };
    return Container(
      decoration: const BoxDecoration(
        color: Colors.white,
        border: Border(bottom: BorderSide(color: fvCleanCardBorder)),
      ),
      child: SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Row(
          children: [
            for (final entry in tabs.entries)
              InkWell(
                key: Key('stock-section-${entry.key}'),
                onTap: () => openSection(entry.key),
                child: Container(
                  padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
                  decoration: BoxDecoration(
                    border: Border(
                      bottom: BorderSide(
                        color: section == entry.key
                            ? const Color(0xFFE65A1E)
                            : Colors.transparent,
                        width: 2.5,
                      ),
                    ),
                  ),
                  child: Text(
                    entry.value,
                    maxLines: 1,
                    style: TextStyle(
                      color: section == entry.key
                          ? const Color(0xFFE65A1E)
                          : fvMuted,
                      fontSize: 14,
                      fontWeight: section == entry.key
                          ? FontWeight.w800
                          : FontWeight.w600,
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Widget _buildKlineTab({
    required StockTechnicalSummary dailySummary,
    required Map<String, dynamic> contextData,
  }) {
    final activeBars = _barsForPeriod(pricePeriod);
    final loadingPeriod =
        pricePeriod == 'day' ? klineLoading : loadingVisual.contains('price-$pricePeriod');
    final errorPeriod = pricePeriod == 'day'
        ? (errors.contains('kline') || (errors.contains('price-day') && activeBars.isEmpty))
        : errors.contains('price-$pricePeriod');
    final nextDiv = contextData['next_dividend'] is Map
        ? fvMap(contextData['next_dividend'])
        : null;
    final prevDiv = contextData['previous_dividend'] is Map
        ? fvMap(contextData['previous_dividend'])
        : null;

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (klineLoading && activeBars.isEmpty && pricePeriod == 'day')
          fvBoundedState('價格圖載入中；其餘個股資訊可先查看', icon: Icons.show_chart)
        else if (errorPeriod && activeBars.isEmpty)
          fvPanel(
            child: Row(
              children: [
                const Expanded(child: Text('價格圖暫時無法使用')),
                TextButton(
                  onPressed: () => pricePeriod == 'day'
                      ? loadKline(force: true)
                      : loadPriceSeries(pricePeriod, force: true),
                  child: const Text('重試'),
                ),
              ],
            ),
          )
        else
          FvCleanTechnicalCard(
            bars: activeBars,
            period: pricePeriod,
            windowBars: windowBars,
            periodLoading: loadingPeriod,
            periodError: errorPeriod,
            onRetryPeriod: () => pricePeriod == 'day'
                ? loadKline(force: true)
                : loadPriceSeries(pricePeriod, force: true),
            onExpand: activeBars.isNotEmpty ? _openExpandedChart : null,
            onPeriodChanged: (next) {
              setState(() => pricePeriod = next);
              if (next != 'day') unawaited(loadPriceSeries(next));
            },
            onWindowChanged: (next) {
              setState(() => windowBars = next);
              if (next > 200 && pricePeriod == 'day' && _dailyBars.length < 200) {
                unawaited(loadKline(force: true));
              }
            },
          ),
        if (dailySummary.bars.isNotEmpty) ...[
          FvReversalSignalCard(summary: dailySummary),
          FvTechnicalBasisCard(
            summary: dailySummary,
            nextDividend: nextDiv,
            previousDividend: prevDiv,
          ),
        ],
      ],
    );
  }

  Widget _buildChipsValuationTab(Map<String, dynamic> detailV2) => Column(
        key: const Key('stock-chips-valuation-tab-view'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Container(
            margin: const EdgeInsets.only(bottom: 10),
            padding: const EdgeInsets.all(3),
            decoration: BoxDecoration(
              color: const Color(0xFFF1F4F7),
              borderRadius: BorderRadius.circular(20),
            ),
            child: Row(
              children: [
                for (final entry in const {'chips': '籌碼', 'valuation': '估值'}.entries)
                  Expanded(
                    child: InkWell(
                      key: Key('chipsval-${entry.key}'),
                      borderRadius: BorderRadius.circular(18),
                      onTap: () => setState(() {
                        chipsValMode = entry.key;
                        _activateSubTab(entry.key);
                      }),
                      child: Container(
                        padding: const EdgeInsets.symmetric(vertical: 8),
                        decoration: BoxDecoration(
                          color: chipsValMode == entry.key
                              ? const Color(0xFFE65A1E)
                              : Colors.transparent,
                          borderRadius: BorderRadius.circular(18),
                        ),
                        child: Center(
                          child: Text(
                            entry.value,
                            style: TextStyle(
                              color: chipsValMode == entry.key ? Colors.white : fvInk,
                              fontWeight: FontWeight.w800,
                              fontSize: 13.5,
                            ),
                          ),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
          Wrap(
            spacing: 7,
            runSpacing: 7,
            children: [
              for (final entry in (chipsValMode == 'chips'
                      ? const {
                          'foreign': '外資',
                          'investment_trust': '投信',
                          'dealer': '自營商',
                          'margin_balance': '融資餘額',
                          'margin_short_balance': '融券餘額',
                          'sbl_short_balance': '借券賣出',
                          'day_trade_shares': '當沖量',
                        }
                      : const {
                          'pe_river': '本益比河流圖',
                          'pb_river': '淨值比河流圖',
                          'yield_river': '殖利率河流圖',
                          'pe': '本益比',
                          'pb': '股價淨值比',
                          'yield': '殖利率',
                        })
                  .entries)
                ChoiceChip(
                  key: Key(
                    'visual-tab-${entry.key.endsWith('_river') ? entry.key.replaceAll('_', '-') : entry.key}',
                  ),
                  label: Text(entry.value),
                  selected: selectedVisual == entry.key,
                  onSelected: (_) => switch (entry.key) {
                    'pe_river' => openPeRiver(),
                    'pb_river' => openPbRiver(),
                    'yield_river' => openYieldRiver(),
                    _ => openVisual(entry.key),
                  },
                ),
            ],
          ),
          const SizedBox(height: 10),
          _buildVisualSeriesSection(),
          if (chipsValMode == 'chips' && fvMap(detailV2['tdcc_chips_v1']).isNotEmpty)
            FvTdccChipsCard(tdcc: fvMap(detailV2['tdcc_chips_v1'])),
          if (chipsValMode == 'valuation' && fvMap(detailV2['peer_pe']).isNotEmpty)
            FvPeerPeCard(peerPe: fvMap(detailV2['peer_pe'])),
        ],
      );

  Widget _buildFinancialsTab(Map<String, dynamic> detailV2) => Column(
        key: const Key('stock-financials-tab-view'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: [
              for (final entry in const {'revenue': '營收', 'eps': '盈餘'}.entries)
                Padding(
                  padding: const EdgeInsets.only(left: 6, bottom: 8),
                  child: ChoiceChip(
                    key: Key('visual-tab-${entry.key}'),
                    label: Text(entry.value),
                    selected: finMode == entry.key,
                    selectedColor: const Color(0xFFE65A1E),
                    labelStyle: TextStyle(
                      color: finMode == entry.key ? Colors.white : fvInk,
                      fontWeight: FontWeight.w700,
                    ),
                    onSelected: (_) {
                      setState(() {
                        finMode = entry.key;
                        selectedVisual = entry.key;
                      });
                      unawaited(openVisual(entry.key, setVisual: false));
                    },
                  ),
                ),
            ],
          ),
          _buildVisualSeriesSection(),
          if (fvMap(detailV2['financial_ratios_v1']).isNotEmpty)
            FvFinancialRatiosCard(ratios: fvMap(detailV2['financial_ratios_v1'])),
        ],
      );

  Widget _buildIntradayTab() {
    if (!_canViewIntraday || _intradayBlocked) {
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              '盤中分鐘走勢限本人持股或自選清單標的',
              style: TextStyle(color: fvInk, fontSize: 15, fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 6),
            const Text(
              '加入自選清單後即可查看 09:00–13:30 實際分鐘走勢，不產生多餘背景報價負載。',
              style: TextStyle(color: fvMuted, fontSize: 12.5),
            ),
            const SizedBox(height: 10),
            FilledButton.icon(
              onPressed: _watchlistBusy ? null : _toggleWatchlist,
              style: FilledButton.styleFrom(backgroundColor: fvTeal),
              icon: const Icon(Icons.star_outline),
              label: Text('加入自選清單 ${widget.symbol}'),
            ),
          ],
        ),
      );
    }

    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        if (_isHeld)
          Padding(
            padding: const EdgeInsets.only(bottom: 8),
            child: Wrap(
              spacing: 8,
              children: [
                ChoiceChip(
                  key: const Key('stock-intraday-chart-tab'),
                  label: const Text('分鐘走勢'),
                  selected: _intradaySubView == 0,
                  onSelected: (_) => setState(() => _intradaySubView = 0),
                ),
                ChoiceChip(
                  key: const Key('stock-intraday-book-tab'),
                  label: const Text('買賣五檔'),
                  selected: _intradaySubView == 1,
                  onSelected: (_) {
                    setState(() => _intradaySubView = 1);
                    if (_orderBookFuture == null) _loadOrderBook();
                  },
                ),
              ],
            ),
          ),
        if (_isHeld && _intradaySubView == 1)
          StockOrderBookPanel(
            symbol: widget.symbol,
            snapshot: _orderBookFuture,
            onRefresh: _loadOrderBook,
          )
        else
          FutureBuilder<dynamic>(
            key: ValueKey('stock-intraday-future-${widget.symbol}'),
            future: _intradayFuture,
            builder: (context, state) {
              if (state.connectionState != ConnectionState.done) {
                return fvBoundedState('盤中分鐘資料載入中');
              }
              if (state.hasError || state.data == null) {
                return fvPanel(
                  child: Row(
                    children: [
                      const Expanded(child: Text('分鐘資料尚無法讀取；不以舊行情冒充即時')),
                      TextButton(
                        onPressed: _refreshIntradayPoints,
                        child: const Text('重試'),
                      ),
                    ],
                  ),
                );
              }
              final root = fvMap(state.data);
              final today = fvText(root['as_of'], missing: '');
              final referenceDate = fvText(root['previous_close_date'], missing: '');
              final previousClose = root['previous_close_source'] ==
                          'official_previous_close' &&
                      today.isNotEmpty &&
                      referenceDate.isNotEmpty &&
                      referenceDate.compareTo(today) < 0
                  ? fvNumber(root['previous_close'])
                  : null;
              return Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  FvIntradayProgressChart(
                    key: ValueKey('stock-minute-chart-${widget.symbol}'),
                    rows: fvRows(root['items']),
                    label: '${widget.symbol} · 今日分鐘走勢',
                    unit: '元／股',
                    height: 215,
                    previousClose: previousClose,
                  ),
                  const Padding(
                    padding: EdgeInsets.fromLTRB(4, 0, 4, 8),
                    child: Text(
                      '固定 09:00–13:30；分鐘線僅顯示實際資料，不補虛構點。',
                      style: TextStyle(color: fvMuted, fontSize: 11),
                    ),
                  ),
                  if (_backfillInFlight.contains(widget.symbol))
                    const Text(
                      '正在查詢歷史 1 分 K（非即時行情）…',
                      style: TextStyle(color: fvMuted, fontSize: 11),
                    )
                  else if (_backfillStatus != null)
                    Row(
                      children: [
                        Expanded(
                          child: Text(
                            switch (_backfillStatus) {
                              'available' => '已讀回券商歷史 1 分 K',
                              'cached_or_throttled' => '回補額度暫未開放；顯示已保存的分鐘點',
                              'missing' => '券商尚無歷史 K 棒；顯示已保存的分鐘點',
                              _ => '券商歷史 K 棒暫不可用；顯示已保存的分鐘點',
                            },
                            style: const TextStyle(color: fvMuted, fontSize: 11),
                          ),
                        ),
                        TextButton(
                          onPressed: () => _requestBackfill(manual: true),
                          child: const Text('重查缺口', style: TextStyle(fontSize: 12)),
                        ),
                      ],
                    ),
                ],
              );
            },
          ),
      ],
    );
  }

  Widget _buildVisualSeriesSection() {
    if (selectedVisual == null) return const SizedBox.shrink();
    List<dynamic> buildRiverKline() => fvRows(values['kline']).isNotEmpty
        ? fvRows(values['kline'])
        : [
            for (final b in _dailyBars)
              {
                'trade_date': b.day.toIso8601String().substring(0, 10),
                'close': b.close,
              },
          ];

    if (selectedVisual == 'pe_river') {
      if ((klineLoading && _dailyBars.isEmpty) ||
          loadingVisual.contains('visual-eps')) {
        return fvBoundedState('本益比估值河流圖載入中...', icon: Icons.waves);
      }
      if (errors.contains('visual-eps') &&
          fvRows(fvMap(values['visual-eps'])['points']).isEmpty) {
        return fvPanel(
          child: Row(
            children: [
              const Expanded(child: Text('EPS 資料讀取失敗')),
              TextButton(onPressed: openPeRiver, child: const Text('重試')),
            ],
          ),
        );
      }
      return FvPeRiverChart(
        klineRows: buildRiverKline(),
        epsRows: fvRows(fvMap(values['visual-eps'])['points']),
      );
    }

    if (selectedVisual == 'pb_river') {
      final finRatios = fvMap(fvMap(values['detail-v2'])['financial_ratios_v1']);
      if ((klineLoading && _dailyBars.isEmpty) ||
          (fvRows(finRatios['quarters']).isEmpty &&
              loadingVisual.contains('visual-pb'))) {
        return fvBoundedState('股價淨值比河流圖載入中...', icon: Icons.waves);
      }
      return FvPbRiverChart(
        klineRows: buildRiverKline(),
        financialRatios: finRatios,
        pbSeriesRows: fvRows(fvMap(values['visual-pb'])['points']),
      );
    }

    if (selectedVisual == 'yield_river') {
      if (klineLoading && _dailyBars.isEmpty) {
        return fvBoundedState('殖利率河流圖載入中...', icon: Icons.waves);
      }
      return FvYieldRiverChart(
        klineRows: buildRiverKline(),
        dividends: fvMap(values['dividends-v1']),
      );
    }

    if (loadingVisual.contains('visual-$selectedVisual')) {
      return fvBoundedState('圖表載入中；其餘資訊可繼續使用', icon: Icons.query_stats);
    }
    if (errors.contains('visual-$selectedVisual')) {
      return fvPanel(
        child: Row(
          children: [
            const Expanded(child: Text('圖表讀取失敗')),
            TextButton(
              onPressed: () => openVisual(selectedVisual!),
              child: const Text('重試'),
            ),
          ],
        ),
      );
    }

    final result = fvMap(values['visual-$selectedVisual']);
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
        .where((point) => fvChartNumber(point['value']) != null)
        .toList();
    if (selectedVisual == 'eps' &&
        _usableVisualSeriesPoints(result) == 1 &&
        usable.isNotEmpty) {
      final latest = usable.last;
      final year = fvText(latest['date']).substring(0, 4);
      return fvPanel(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              '已發布單季 EPS · $year',
              style: const TextStyle(fontWeight: FontWeight.w800, color: fvInk),
            ),
            const SizedBox(height: 6),
            Text(
              '${fvText(latest['value'])} 元／股 · ${fvText(latest['date'])}',
              style: const TextStyle(color: fvInk),
            ),
            const SizedBox(height: 5),
            const Text(
              '目前只有單季合格資料；不推算四季 EPS／TTM。',
              style: TextStyle(color: fvMuted, fontSize: 12),
            ),
          ],
        ),
      );
    }
    if (_usableVisualSeriesPoints(result) < 2) {
      return Column(
        children: [
          fvBoundedState(
            '歷史資料不足：${fvText(result['missing_reason'], missing: '尚未就緒')}',
          ),
          if (selectedVisual == 'pe' || selectedVisual == 'pb')
            _twoYearValuationCard(result, label),
        ],
      );
    }
    if (selectedVisual == 'revenue' || selectedVisual == 'eps') {
      final monthlyClose =
          fvMonthlyCloseMap(fvRows(fvMap(values['price-month'])['bars']));
      return Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            '資料日 ${fvText(result['data_as_of'])} · ${fvText(result['data_status'])}',
            style: const TextStyle(color: fvMuted, fontSize: 11),
          ),
          if (selectedVisual == 'revenue')
            FvRevenueChart(points: points, monthlyClose: monthlyClose)
          else
            FvEpsChart(points: points, monthlyClose: monthlyClose),
          if (loadingVisual.contains('price-month')) const Text('月底股價載入中'),
          if (errors.contains('price-month'))
            TextButton(
              onPressed: () => loadPriceSeries('month', force: true),
              child: const Text('月底股價未更新，重試；營收與 EPS 仍可閱讀'),
            ),
          Text(
            '來源：${fvRows(result['source_ids']).join('、')}',
            style: const TextStyle(color: fvMuted, fontSize: 11),
          ),
        ],
      );
    }
    return Column(
      children: [
        Row(
          children: [
            Expanded(
              child: Text(
                '資料日 ${fvText(result['data_as_of'])} · ${fvText(result['data_status'])}',
                style: const TextStyle(color: fvMuted, fontSize: 11),
              ),
            ),
            IconButton(
              key: const Key('valuation-chart-expand'),
              tooltip: '放大估值圖',
              onPressed: () => expandVisual(result, label),
              icon: const Icon(Icons.open_in_full, color: fvTeal),
            ),
          ],
        ),
        FvVisualSeriesChart(
          rows: points,
          label: label,
          unit: fvText(result['unit']),
          dailyTable: !const {'revenue', 'eps'}.contains(selectedVisual),
          tableSummary: _visualTableSummary(selectedVisual),
          bars: const {
            'foreign',
            'investment_trust',
            'dealer',
            'revenue',
            'eps',
            'day_trade_shares',
          }.contains(selectedVisual),
        ),
        Text(
          '來源：${fvRows(result['source_ids']).join('、')}',
          style: const TextStyle(color: fvMuted, fontSize: 11),
        ),
        if (selectedVisual == 'pe' || selectedVisual == 'pb')
          _twoYearValuationCard(result, label),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    final header = fvMap(values['header']);
    final nonEquity = _nonEquity;
    final name = fvText(
      header['stock_name'],
      missing: widget.symbol,
    );
    final position =
        positions.isEmpty ? <String, dynamic>{} : fvMap(positions.first);
    final detailV2 = fvMap(values['detail-v2']);
    final contextData = fvMap(values['context']);
    final dailySummary = _dailySummary;
    final latestCloseNum = fvNumber(header['close']);

    return PopScope<bool>(
      canPop: false,
      onPopInvokedWithResult: (didPop, _) {
        if (didPop) return;
        if (Navigator.of(context).canPop()) {
          Navigator.of(context).pop(_watchlistChanged);
        }
      },
      child: Scaffold(
        backgroundColor: fvCleanBg,
        appBar: AppBar(
          backgroundColor: fvCleanBg,
          surfaceTintColor: fvCleanBg,
          elevation: 0,
          foregroundColor: fvInk,
          title: Text(
            '${widget.symbol} $name',
            style: const TextStyle(fontWeight: FontWeight.w800),
          ),
          actions: [
            IconButton(
              key: const Key('stock-ai-assistant-button'),
              tooltip: '開啟 AI 助理',
              onPressed: () => _openAiAssistant(name),
              icon: const Icon(Icons.smart_toy_outlined, color: Color(0xFFE65A1E)),
            ),
            IconButton(
              tooltip: _isWatched ? '從自選清單移除' : '加入自選清單',
              onPressed: _watchlistBusy ? null : _toggleWatchlist,
              icon: Icon(
                _isWatched ? Icons.star : Icons.star_border,
                color: _isWatched ? const Color(0xFFD49B1A) : fvInk,
              ),
            ),
          ],
        ),
        body: Center(
          child: SizedBox(
            width: 960,
            child: Column(
              children: [
                _buildCompactTopHeader(
                  name: name,
                  header: header,
                ),
                _buildMainTabs(nonEquity),
                Expanded(
                  child: RefreshIndicator(
                    onRefresh: () async {
                      await loadPrimary(force: true);
                      if (!mounted) return;
                      if (section == 'kline' && pricePeriod != 'day') {
                        await loadPriceSeries(pricePeriod, force: true);
                      } else if (section == 'intraday' && _canViewIntraday) {
                        _refreshIntradayPoints();
                      } else if ((section == 'chips_valuation' || section == 'financials') &&
                          !nonEquity &&
                          selectedVisual != null &&
                          selectedVisual != 'yield_river') {
                        final metric = switch (selectedVisual) {
                          'pe_river' => 'eps',
                          'pb_river' => 'pb',
                          _ => selectedVisual!,
                        };
                        values.remove('visual-$metric');
                        await openVisual(metric, setVisual: false);
                      }
                    },
                    child: ListView(
                      controller: scrollController,
                      key: const Key('final-stock-detail-scroll'),
                      padding: const EdgeInsets.fromLTRB(14, 10, 14, 36),
                      children: [
                        if (section == 'summary')
                          _buildSummaryTab(
                            position: position,
                            summary: dailySummary,
                            contextData: contextData,
                            detailV2: detailV2,
                          )
                        else if (section == 'intraday')
                          _buildIntradayTab()
                        else if (section == 'safety' && !nonEquity)
                          FvSafetyAssessmentTab(safety: fvMap(values['safety-v1']))
                        else if (section == 'chips_valuation' && !nonEquity)
                          _buildChipsValuationTab(detailV2)
                        else if (section == 'dividend')
                          FvDividendTab(dividends: fvMap(values['dividends-v1']))
                        else if (section == 'financials' && !nonEquity)
                          _buildFinancialsTab(detailV2)
                        else if (section == 'profile')
                          nonEquity
                              ? FvEtfProfileView(
                                  symbol: widget.symbol,
                                  stockName: name,
                                  etfProfile: fvMap(values['etf-profile-v1']),
                                  dividends: fvMap(values['dividends-v1']),
                                )
                              : FvCompanyProfileTable(
                                  profile: fvMap(detailV2['company_profile']),
                                  financialRatios: fvMap(detailV2['financial_ratios_v1']),
                                  conferences: fvMap(detailV2['investor_conferences_v1']),
                                  safety: fvMap(values['safety-v1']),
                                  peerPe: fvMap(detailV2['peer_pe']),
                                  valuation: fvMap(values['valuation-v1']),
                                  dividends: fvMap(values['dividends-v1']),
                                  priceAsOfDate: fvText(header['trade_date'], missing: ''),
                                  latestClose: latestCloseNum,
                                )
                        else
                          _buildKlineTab(
                            dailySummary: dailySummary,
                            contextData: contextData,
                          ),
                        const SizedBox(height: 10),
                        OutlinedButton(
                          key: const Key('stock-watchlist-toggle-button'),
                          onPressed: _watchlistBusy ? null : _toggleWatchlist,
                          style: OutlinedButton.styleFrom(
                            foregroundColor: _isWatched ? fvInk : fvTeal,
                            backgroundColor: Colors.white,
                            side: BorderSide(
                              color: _isWatched ? fvCleanCardBorder : fvTeal,
                            ),
                            padding: const EdgeInsets.symmetric(vertical: 13),
                            shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(14),
                            ),
                          ),
                          child: Text(
                            _isWatched
                                ? '從自選清單移除 ${widget.symbol}'
                                : '加入自選清單 ${widget.symbol}',
                            style: const TextStyle(fontSize: 14.5, fontWeight: FontWeight.w800),
                          ),
                        ),
                        const SizedBox(height: 12),
                        const Text(
                          '本頁提供研究資訊，不構成投資建議。資料可能不完整、過期或暫時無法取得，請以標示的資料日期與來源為準。',
                          style: TextStyle(color: fvMuted, fontSize: 11.5, height: 1.45),
                        ),
                        const SizedBox(height: 20),
                      ],
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
