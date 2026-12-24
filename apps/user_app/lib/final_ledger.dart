import 'dart:async';

import 'package:flutter/material.dart';

import 'dividend_pending.dart';
import 'final_portfolio_report.dart';
import 'final_perf.dart';
import 'final_visual_common.dart';
import 'taiex_card.dart';
import 'main.dart' as legacy;

/// The query timestamp is not the timestamp of an actual market quote.
String holdingsQuoteStatusCaption(Map<String, dynamic> data, DateTime taipeiNow) {
  final checked = fvText(data['checked_at']);
  final positions = fvRows(data['positions']);
  final today = '${taipeiNow.year.toString().padLeft(4, '0')}-'
      '${taipeiNow.month.toString().padLeft(2, '0')}-'
      '${taipeiNow.day.toString().padLeft(2, '0')}';
  final observedDates = <String>[];
  var todayCount = 0;
  for (final position in positions) {
    final row = fvMap(position);
    final date = fvText(row['price_date'], missing: '');
    if (RegExp(r'^\d{4}-\d{2}-\d{2}$').hasMatch(date)) {
      observedDates.add(date);
    }
    if (date == today &&
        row['price_status'] == 'available' &&
        row['quote_state'] == 'intraday' &&
        (row['price_source'] == 'twse_mis' ||
            row['price_source'] == 'shioaji')) {
      todayCount++;
    }
  }
  observedDates.sort();
  final lastPriceDate = observedDates.isEmpty
      ? '無有效報價日期'
      : '最近價日 ${observedDates.last}';
  final refreshStatus = fvText(data['refresh_status'], missing: '');
  if (data['session'] == 'regular') {
    final issue = refreshStatus == 'blocked'
        ? '盤中來源未啟用'
        : refreshStatus == 'unavailable'
            ? '盤中來源更新失敗'
            : positions.isNotEmpty && todayCount == 0
                ? '尚未取得今日盤中報價'
                : todayCount < positions.length
                    ? '部分持股未取得今日盤中報價'
                    : '當日報價已取得';
    return '查詢 ${checked}（非報價時間） · ${issue} · '
        '當日價 ${todayCount}/${positions.length} · ${lastPriceDate}';
  }
  final phase = data['session'] == 'closing_pending_eod'
      ? '收盤待正式資料'
      : '正式／休市';
  return '查詢 ${checked}（非報價時間） · ${phase} · ${lastPriceDate}';
}

class FinalLedgerPage extends StatefulWidget {
  const FinalLedgerPage(
    this.api, {
    this.onOpenStock,
    this.active = true,
    this.now = DateTime.now,
    super.key,
  });

  final legacy.Api api;
  final ValueChanged<String>? onOpenStock;
  final bool active;
  final DateTime Function() now;

  @override
  State<FinalLedgerPage> createState() => _FinalLedgerPageState();
}

class _FinalLedgerPageState extends State<FinalLedgerPage>
    with WidgetsBindingObserver {
  int section = 0;
  int recordGrouping = 0;
  int yearFilter = DateTime.now().year;
  final Map<String, Future<dynamic>> requestCache = {};
  late Future<List<dynamic>> coreData = loadCore();
  List<dynamic>? deferredCore;
  int deferredGeneration = 0;
  Future<List<dynamic>>? sectionData;
  Timer? quoteTimer;
  Timer? recalcTimer;
  bool quoteBusy = false;
  bool pnlRecalcBusy = false;
  bool recalcPollBusy = false;
  Map<String, dynamic>? recalcStatus;
  bool pnlRequestFinished = false;
  bool dividendScanBusy = false;
  Map<String, dynamic>? pendingDividends;
  bool foreground = true;
  int quoteGeneration = 0;
  DateTime? offSessionQuoteDate;
  DateTime? post1430QuoteDate;
  Map<String, dynamic>? intraday;
  String? quoteError;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    loadDeferredCore();
    foreground = WidgetsBinding.instance.lifecycleState == null ||
        WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) startQuotes();
    });
  }

  bool get quotesActive =>
      widget.active &&
      section == 0 &&
      foreground &&
      (ModalRoute.of(context)?.isCurrent ?? true);

  DateTime get taipeiNow =>
      widget.now().toUtc().add(const Duration(hours: 8));

  bool _sameTaipeiDay(DateTime? left, DateTime right) =>
      left != null &&
      left.year == right.year &&
      left.month == right.month &&
      left.day == right.day;

  bool _marketHoursAt(DateTime taipei) {
    final minutes = taipei.hour * 60 + taipei.minute;
    return taipei.weekday <= 5 && minutes >= 540 && minutes < 810;
  }

  bool get marketHours => _marketHoursAt(taipeiNow);

  bool _after1430(DateTime taipei) {
    final minutes = taipei.hour * 60 + taipei.minute;
    return taipei.weekday <= 5 && minutes >= 870;
  }

  bool _closingPending(DateTime taipei) {
    final minutes = taipei.hour * 60 + taipei.minute;
    return taipei.weekday <= 5 && minutes >= 810 && minutes < 870;
  }

  void startQuotes() {
    quoteTimer?.cancel();
    if (!quotesActive) return;
    final now = taipeiNow;
    if (_marketHoursAt(now)) {
      quoteTimer = Timer.periodic(const Duration(minutes: 1), (_) {
        if (!marketHours) {
          quoteTimer?.cancel();
          startQuotes();
        } else if (quotesActive) {
          unawaited(refreshQuotes());
        }
      });
      unawaited(refreshQuotes());
      return;
    }
    if (_after1430(now)) {
      if (!_sameTaipeiDay(post1430QuoteDate, now)) {
        unawaited(refreshQuotes());
      }
      return;
    }
    if (!_sameTaipeiDay(offSessionQuoteDate, now)) {
      unawaited(refreshQuotes());
    }
    if (_closingPending(now)) {
      final handoff = DateTime(now.year, now.month, now.day, 14, 30);
      final delay = handoff.difference(now);
      if (!delay.isNegative) {
        quoteTimer = Timer(delay, () {
          if (quotesActive) unawaited(refreshQuotes());
        });
      }
    }
  }

  Future<void> refreshQuotes({bool force = false}) async {
    if (!quotesActive || quoteBusy) return;
    final generation = quoteGeneration;
    setState(() => quoteBusy = true);
    try {
      final result = await (force
              ? widget.api.post('/api/v1/me/portfolio/quotes/refresh', const {})
              : widget.api.get('/api/v1/me/portfolio/quotes'))
          // A rejected US-region MIS request may require the private Taiwan
          // Cloud Run hop (5s direct + identity + 12s proxy + DB round-trip).
          // A 9s client deadline discarded otherwise successful refreshes.
          .timeout(const Duration(seconds: 28));
      if (mounted && generation == quoteGeneration && quotesActive) {
        final local = taipeiNow;
        setState(() {
          intraday = Map<String, dynamic>.from(result as Map);
          quoteError = null;
          if (!_marketHoursAt(local)) {
            offSessionQuoteDate = local;
            if (_after1430(local)) post1430QuoteDate = local;
          }
        });
        if (intraday!['market_open'] == false && !_closingPending(local)) {
          quoteTimer?.cancel();
        }
      }
    } catch (_) {
      if (mounted && generation == quoteGeneration && quotesActive) {
        setState(() => quoteError = '報價暫時無法更新，保留最後資料；請查看報價時間');
      }
    } finally {
      if (mounted && generation == quoteGeneration) {
        setState(() => quoteBusy = false);
      }
    }
  }

  @override
  void didUpdateWidget(FinalLedgerPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.active != widget.active) {
      if (widget.active) widget.api.usage.select('journal');
      quoteGeneration++;
      quoteBusy = false;
      quoteTimer?.cancel();
      if (widget.active && section == 0) {
        // Re-entering the holdings tab must NOT restart the quote/EOD clock.
        // Refresh owner cash/snapshot independently of the MIS quote cycle.
        requestCache.remove('/api/v1/me/portfolio/snapshot');
        coreData = loadCore();
        intraday = null;
        startQuotes();
      }
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    foreground = state == AppLifecycleState.resumed;
    if (!foreground) {
      quoteTimer?.cancel();
      quoteGeneration++;
      quoteBusy = false;
    } else if (section == 0) {
      startQuotes();
    }
  }

  @override
  void dispose() {
    quoteGeneration++;
    deferredGeneration++;
    quoteTimer?.cancel();
    recalcTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  Future<dynamic> safe(String path) async {
    try {
      return await widget.api.get(path).timeout(const Duration(seconds: 9));
    } catch (_) {
      return null;
    }
  }

  Future<dynamic> cached(String path) =>
      requestCache.putIfAbsent(path, () => safe(path));

  // The first holdings frame must not wait for history, annual PnL, or queue.
  Future<List<dynamic>> loadCore() async {
    final stopwatch = Stopwatch()..start();
    try {
      final snapshot = await cached('/api/v1/me/portfolio/snapshot');
      if (snapshot is Map &&
          snapshot['items'] is List &&
          snapshot['positions'] is List) {
        return [snapshot['items'], snapshot['positions'], snapshot];
      }
      // Compatibility fallback for previous revisions and bounded failure.
      return await Future.wait([
        cached('/api/v1/me/portfolio/summary'),
        cached('/api/v1/me/journal/positions'),
        safe('/api/v1/me/cash-position'),
      ]);
    } finally {
      stopwatch.stop();
      FinalPerf.recordCore('ledger', stopwatch.elapsed);
    }
  }

  // The holdings first paint needs annual PnL and queue status only.
  // History is requested once when the Records section is actually opened.
  void loadDeferredCore() {
    final generation = ++deferredGeneration;
    final currentYear = DateTime.now().year;
    coreData.then((_) {
      final paths = [
        '/api/v1/me/journal/pnl?year=$currentYear',
        '/api/v1/me/journal/recalculation-status',
      ];
      for (var index = 0; index < paths.length; index++) {
        final slot = index;
        unawaited(cached(paths[slot]).then((value) {
          if (!mounted || generation != deferredGeneration) return;
          setState(() {
            final next = List<dynamic>.from(deferredCore ?? [null, null]);
            next[slot] = value;
            deferredCore = next;
            if (slot == 0) pnlRequestFinished = true;
          });
        }));
      }
      unawaited(cached('/api/v1/me/dividends/pending').then((value) {
        if (!mounted || generation != deferredGeneration) return;
        if (value is Map) {
          setState(() => pendingDividends = Map<String, dynamic>.from(value));
        }
      }));
    });
  }

  Future<void> openPendingDividends() async {
    final changed = await showPendingDividendsSheet(
      context,
      api: widget.api,
      now: widget.now,
      initialData: pendingDividends,
    );
    if (mounted) {
      if (changed) {
        reload();
      } else {
        requestCache.remove('/api/v1/me/dividends/pending');
        final refreshed = await safe('/api/v1/me/dividends/pending');
        if (mounted && refreshed is Map) {
          setState(() => pendingDividends = Map<String, dynamic>.from(refreshed));
        }
      }
    }
  }

  Future<void> scanHistoricalDividends() async {
    if (dividendScanBusy) return;
    setState(() => dividendScanBusy = true);
    try {
      final result = await widget.api
          .post('/api/v1/me/dividends/scan', const {})
          .timeout(const Duration(seconds: 18));
      requestCache.remove('/api/v1/me/dividends/pending');
      final refreshed = await safe('/api/v1/me/dividends/pending');
      if (!mounted) return;
      if (refreshed is Map) {
        setState(() => pendingDividends = Map<String, dynamic>.from(refreshed));
      }
      final summary = fvMap(result);
      final created = fvInt(summary['newly_created']);
      final recalc = fvInt(summary['recalculated']);
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('歷史股利掃描完成：新增 $created 筆、更新 $recalc 筆')),
      );
      if (fvInt(pendingDividends?['pending_count']) > 0) {
        await openPendingDividends();
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('歷史股利掃描失敗，請稍後重試')),
        );
      }
    } finally {
      if (mounted) setState(() => dividendScanBusy = false);
    }
  }

  Future<List<dynamic>> loadSection(int target, int year) {
    return switch (target) {
      1 => widget.api.get('/api/v1/me/journal/records?year=$year')
          .timeout(const Duration(seconds: 18)).then((response) {
            final data = fvMap(response);
            if (data['ledger_version'] == null ||
                data['source'] != 'owner_ledger_derived') {
              throw const FormatException('紀錄摘要來源或版本無效');
            }
            return <dynamic>[
              fvRows(data['history']), fvRows(data['monthly']),
              fvRows(data['symbols']), fvRows(data['annual']),
            ];
          }),
      // Chart report owns a lazy private snapshot-history read. Do not load
      // annual PnL / XIRR / transactions for the report tab.
      2 => Future.value(const <dynamic>[]),
      _ => Future.value(const <dynamic>[]),
    };
  }

  void reload() {
    quoteGeneration++;
    quoteTimer?.cancel();
    setState(() {
      requestCache.clear();
      deferredCore = null;
      pendingDividends = null;
      pnlRequestFinished = false;
      coreData = loadCore();
      sectionData = section == 0 ? null : loadSection(section, yearFilter);
      intraday = null;
      quoteError = null;
      quoteBusy = false;
      offSessionQuoteDate = null;
      post1430QuoteDate = null;
    });
    loadDeferredCore();
    if (section == 0) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) startQuotes();
      });
    }
  }

  void selectYear(int year) {
    if (year == yearFilter) return;
    setState(() {
      yearFilter = year;
      if (section == 1 || section == 2) {
        sectionData = loadSection(section, year);
      }
    });
  }

  Widget yearSelector() {
    final currentYear = DateTime.now().year;
    return MenuAnchor(
      builder: (context, controller, child) => OutlinedButton.icon(
        key: const Key('ledger-year-selector'),
        onPressed: () =>
            controller.isOpen ? controller.close() : controller.open(),
        icon: const Icon(Icons.calendar_month, size: 18),
        label: Text('年度：$yearFilter'),
      ),
      menuChildren: [
        for (var year = currentYear; year >= currentYear - 5; year--)
          MenuItemButton(
            onPressed: () => selectYear(year),
            child: Text('$year 年'),
          ),
      ],
    );
  }

  bool _isMissingBrokerProfileError(Object error) =>
      error.toString().contains('請先在券商設定保存手續費折扣與最低費用');

  String _readableApiError(Object error) {
    final text = error.toString().replaceFirst(RegExp(r'^Exception:\s*'), '').trim();
    return text.isEmpty ? '請稍後再試' : text;
  }

  Future<dynamic> _previewTradeWithBrokerSetup(Map<String, dynamic> payload) async {
    try {
      return await widget.api
          .post('/api/v1/me/journal/preview', payload)
          .timeout(const Duration(seconds: 10));
    } catch (error) {
      if (!_isMissingBrokerProfileError(error) || !mounted) rethrow;
      final configured = await legacy.showBrokerFeeSetupDialog(context, widget.api);
      if (!configured || !mounted) return null;
      return await widget.api
          .post('/api/v1/me/journal/preview', payload)
          .timeout(const Duration(seconds: 10));
    }
  }

  Future<void> addTrade() async {
    final payload = await legacy.transactionDialog(context, api: widget.api);
    if (payload == null) return;
    var saveStarted = false;
    try {
      final preview = await _previewTradeWithBrokerSetup(payload);
      if (preview == null || !mounted) return;
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('交易試算'),
          content: SingleChildScrollView(child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('預估淨收付 ${legacy.accountingNumber(preview['net_cash_flow'])}'),
            Text('預估已實現損益 ${legacy.accountingNumber(preview['transaction_realized_pnl'], missing: '不適用')}'),
            Text('交易後股數 ${legacy.accountingNumber(preview['remaining_shares'])}'),
            Text('交易後平均成本 ${legacy.accountingNumber(preview['remaining_average_cost'], decimals: 2)}'),
            const SizedBox(height: 12),
            const Text('此為試算，尚未入帳。請確認實際成交價格、股數與費稅。'),
          ])),
          actions: [
            TextButton(onPressed: () => Navigator.pop(context, false), child: const Text('取消')),
            FilledButton(onPressed: () => Navigator.pop(context, true), child: const Text('確認成交並儲存')),
          ],
        ),
      );
      if (confirmed != true || !mounted) return;
      saveStarted = true;
      final saved = await widget.api.post('/api/v1/me/journal/events', {
        ...payload,
        'expected_ledger_version': preview['based_on_ledger_version'],
        'expected_broker_profile_version': preview['broker_profile_version'],
      });
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('交易已保存：股數 ${legacy.accountingNumber(fvMap(saved['transaction_result'])['remaining_shares'])}；${legacy.portfolioPendingMessage}')),
      );
      reload();
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(saveStarted
              ? '交易結果尚未確認，請先重新載入核對紀錄'
              : '試算失敗：${_readableApiError(error)}')),
        );
        if (saveStarted) reload();
      }
    }
  }

  Future<void> correctTrade(Map<String, dynamic> row) async {
    final replacement = await legacy.transactionDialog(
      context,
      api: widget.api,
      initial: row,
      title: '建立更正',
    );
    if (replacement == null || !mounted) return;
    Future<dynamic> submitCorrection() => widget.api.post(
          '/api/v1/me/journal/events/${row['event_id']}/corrections',
          {
            'expected_version': row['record_version'],
            'replacement': replacement,
          },
        );
    try {
      try {
        await submitCorrection();
      } catch (error) {
        if (!_isMissingBrokerProfileError(error) || !mounted) rethrow;
        final configured = await legacy.showBrokerFeeSetupDialog(context, widget.api);
        if (!configured || !mounted) return;
        await submitCorrection();
      }
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text(legacy.portfolioPendingMessage)),
      );
      reload();
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('更正結果尚未確認，請重新載入核對紀錄')),
        );
        reload();
      }
    }
  }

  Future<void> deleteTrade(Map<String, dynamic> row) async {
    final confirmed = await showDialog<bool>(
      context: context,
      barrierDismissible: false,
      builder: (dialogContext) => AlertDialog(
        title: const Text('刪除這筆交易？'),
        content: const Text(
          '系統會用作廢（REVERSAL）取消這筆交易，不會物理刪除原始紀錄。'
          '持股與損益會重新計算，原始資料仍保留供稽核。',
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(dialogContext, false),
            child: const Text('取消'),
          ),
          FilledButton(
            style: FilledButton.styleFrom(
              backgroundColor: Theme.of(dialogContext).colorScheme.error,
              foregroundColor: Theme.of(dialogContext).colorScheme.onError,
            ),
            onPressed: () => Navigator.pop(dialogContext, true),
            child: const Text('確認刪除'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    try {
      await widget.api.post(
        '/api/v1/me/journal/events/${row['event_id']}/reversals',
        {'expected_version': row['record_version']},
      );
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('交易已作廢，持股與損益重新計算中')),
      );
      reload();
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('作廢結果尚未確認，請重新載入核對紀錄；相依交易可能阻擋作廢'),
          ),
        );
        reload();
      }
    }
  }

  bool recalcActive(Map<String, dynamic>? value) =>
      {'QUEUED', 'RUNNING', 'CANCEL_REQUESTED'}.contains(value?['status']);

  String recalcLabel(Map<String, dynamic>? value) {
    return switch (value?['status']) {
      'QUEUED' => '完整報表同步排隊中（不影響年度損益）',
      'RUNNING' => '完整報表背景同步中（不影響年度損益）',
      'CANCEL_REQUESTED' => '正在中止重算…',
      'FAILED' => '重算失敗：${fvText(value?['message'], missing: '可重新嘗試')}',
      'CANCELLED' => '本次重算已中止：${fvText(value?['message'], missing: '可重新嘗試')}',
      _ => '',
    };
  }

  void startRecalcPolling() {
    if (!recalcActive(recalcStatus) || recalcTimer?.isActive == true) return;
    recalcTimer = Timer.periodic(const Duration(seconds: 3), (_) {
      unawaited(refreshRecalcStatus());
    });
  }

  Future<void> refreshRecalcStatus() async {
    if (!mounted || recalcPollBusy) return;
    recalcPollBusy = true;
    try {
      final result = await widget.api
          .get('/api/v1/me/journal/recalculation-status')
          .timeout(const Duration(seconds: 9));
      if (!mounted) return;
      final next = Map<String, dynamic>.from(result as Map);
      final wasActive = recalcActive(recalcStatus);
      setState(() => recalcStatus = next);
      if (recalcActive(next)) {
        startRecalcPolling();
      } else {
        recalcTimer?.cancel();
        if (wasActive) reload();
      }
    } catch (_) {
      // Keep the last visible state; user can manually refresh the page.
    } finally {
      recalcPollBusy = false;
    }
  }

  Future<void> recalculatePnl() async {
    if (pnlRecalcBusy) return;
    setState(() => pnlRecalcBusy = true);
    try {
      final result =
          await widget.api.post('/api/v1/me/journal/recalculate', const {});
      if (!mounted) return;
      final nextStatus = Map<String, dynamic>.from(result as Map);
      setState(() => recalcStatus = recalcActive(nextStatus) ? nextStatus : null);
      if (recalcActive(nextStatus)) {
        startRecalcPolling();
      } else {
        recalcTimer?.cancel();
        reload();
      }
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('本年已實現損益已更新')),
      );
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('損益重新計算無法排入，請稍後重試')),
        );
      }
    } finally {
      if (mounted) setState(() => pnlRecalcBusy = false);
    }
  }

  String assetWan(Object? value) {
    if (value == null) return '—';
    final amount = double.tryParse('$value');
    if (amount == null || !amount.isFinite) return '—';
    return '${(amount / 10000).toStringAsFixed(1)} 萬元';
  }

  String summaryMoney(String currency, Object? value) {
    if (value == null) return '資料不足';
    return currency == 'TWD'
        ? assetWan(value)
        : '$currency ${legacy.accountingNumber(value)}';
  }

  Future<void> editCashPosition() async {
    final saved = await legacy.showCashPositionEditor(context, widget.api);
    if (saved && mounted) reload();
  }

  Widget assetOverview(Map<String, dynamic> assets) {
    final cash = fvMap(assets['cash']);
    final cashText = cash['cash_status'] == 'available'
        ? assetWan(cash['cash_balance']) : '未設定';
    final formalAssets = assets['asset_status'] == 'available';
    final referenceAssets = !formalAssets &&
        assets['reference_asset_status'] == 'available';
    final partialAssets = !formalAssets && !referenceAssets &&
        assets['reference_partial_asset_status'] == 'partial';
    final totalText = formalAssets
        ? assetWan(assets['total_asset_value'])
        : referenceAssets
            ? assetWan(assets['reference_total_asset_value'])
            : partialAssets
                ? assetWan(assets['reference_partial_asset_value'])
                : '待完整估值';
    return Card(
      key: const Key('ledger-total-assets'),
      color: Colors.white,
      margin: const EdgeInsets.only(bottom: 10),
      elevation: 0,
      clipBehavior: Clip.antiAlias,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
      child: Container(
        decoration: fvPastelDecoration(tone: FvCardTone.peach),
        padding: const EdgeInsets.all(12),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('總資產', style: TextStyle(color: fvInk,
            fontSize: 16, fontWeight: FontWeight.w800)),
          const SizedBox(height: 8),
          Row(children: [
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                const Text('現金部位', style: TextStyle(color: fvMuted, fontSize: 11)),
                Text(cashText, maxLines: 1, overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: fvInk, fontSize: 23,
                    fontWeight: FontWeight.w800)),
                TextButton.icon(
                  key: const Key('ledger-cash-edit'),
                  onPressed: editCashPosition,
                  style: TextButton.styleFrom(
                    foregroundColor: fvTeal,
                    padding: EdgeInsets.zero,
                    minimumSize: const Size(0, 28),
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                  icon: const Icon(Icons.edit_outlined, size: 15),
                  label: Text(cash['cash_status'] == 'available' ? '調整現金' : '設定現金'),
                ),
              ])),
            const SizedBox(width: 8),
            Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(partialAssets ? '現金＋已計價部分'
                    : referenceAssets ? '現金＋參考市值' : '現金＋持股市值',
                  style: const TextStyle(color: fvMuted, fontSize: 11)),
                Text(totalText, maxLines: 1, overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: fvInk, fontSize: 20,
                    fontWeight: FontWeight.w800)),
              ])),
          ]),
          const SizedBox(height: 5),
          Text(partialAssets
              ? '僅含已取得報價的持股，未計價部分不包含在內'
              : referenceAssets
                  ? '萬元／小數一位 · 參考估值非正式結算 ·「我的」可修改現金'
                  : '萬元／小數一位 · 可至「我的 → 現金部位」修改',
            maxLines: 2, overflow: TextOverflow.ellipsis,
            style: const TextStyle(color: fvMuted, fontSize: 10)),
        ]),
      ),
    );
  }

  Widget metricGrid({
    required String marketValue,
    required String daily,
    required String dailyNote,
    required Object? dailyAmount,
    required String unrealized,
    required String unrealizedReturn,
    required String ytd,
    required Object? unrealizedAmount,
    required Object? unrealizedReturnAmount,
    required Object? ytdAmount,
    required Map<String, dynamic> aggregate,
    required bool withheld,
    required bool usingReference,
    required bool usingPartial,
  }) => Card(
    margin: const EdgeInsets.only(bottom: 10),
    elevation: 0,
    clipBehavior: Clip.antiAlias,
    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(22)),
    child: Container(
      padding: const EdgeInsets.all(18),
      decoration: fvPastelDecoration(tone: FvCardTone.mint, radius: 22),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Row(children: [
        const Icon(Icons.account_balance_wallet_outlined, color: fvTeal, size: 22),
        const SizedBox(width: 9),
        Expanded(child: Text(usingPartial ? '持股已計價小計'
            : usingReference ? '持股參考市值' : '持股市值',
          style: const TextStyle(color: fvInk, fontSize: 17, fontWeight: FontWeight.w800))),
        fvStatusPill(withheld ? 'partial' :
          aggregate['valuation_status'] ?? aggregate['aggregate_status'] ?? 'partial'),
      ]),
      const SizedBox(height: 8),
      Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Expanded(flex: 11, child: Text(marketValue,
          key: const Key('ledger-market-value-hero'),
          maxLines: 2, overflow: TextOverflow.ellipsis,
          style: TextStyle(color: withheld && !usingReference && !usingPartial
              ? fvMuted : fvInk, fontSize: 28,
              fontWeight: FontWeight.w900, height: 1.17))),
        const SizedBox(width: 12),
        Expanded(flex: 9, child: Column(
          key: const Key('ledger-ytd-same-row'),
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text('本年已實現損益',
                style: TextStyle(color: fvMuted, fontSize: 12)),
            const SizedBox(height: 3),
            Text(ytd, maxLines: 2, overflow: TextOverflow.ellipsis,
                style: TextStyle(color: fvSignedColor(ytdAmount),
                    fontSize: 20, fontWeight: FontWeight.w800)),
            Text(ytd == '待更新／尚未確認' ? '等候損益批次'
                : ytd == '資料不足' ? '年度損益未確認'
                : ytd == '0.0 萬元' ? '本年度確認無交易'
                : '已實現損益',
                maxLines: 1, overflow: TextOverflow.ellipsis,
                style: TextStyle(color: fvSignedColor(ytdAmount),
                    fontSize: 11, fontWeight: FontWeight.w600)),
          ],
        )),
      ]),
      const SizedBox(height: 8),
      // Only one Hero. Secondary totals stay visually subordinate and share
      // the same panel rather than occupying two large empty white cards.
      const Divider(height: 14),
      LayoutBuilder(builder: (context, constraints) {
        final fields = <Widget>[
          _compactMetric(
              aggregate['day_change_status'] != 'available' &&
                      fvInt(aggregate['day_priced_symbol_count']) > 0
                  ? '當日損益小計'
                  : '當日損益',
              daily, note: dailyNote, color: fvSignedColor(dailyAmount)),
          _compactMetric(usingPartial ? '已計價損益小計'
              : usingReference ? '參考未實現損益' : '未實現損益', unrealized,
              note: '報酬 $unrealizedReturn',
              color: withheld && !usingReference && !usingPartial
                  ? fvMuted : fvSignedColor(unrealizedAmount)),
        ];
        if (constraints.maxWidth < 420) {
          return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Expanded(child: fields[0]), const SizedBox(width: 10),
              Expanded(child: fields[1]),
            ]),
          ]);
        }
        return Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (var i = 0; i < fields.length; i++) ...[
            if (i > 0) const SizedBox(width: 20),
            Expanded(child: fields[i]),
          ],
        ]);
      }),
      const SizedBox(height: 10),
      Row(children: [
        const Icon(Icons.update, color: fvMuted, size: 15),
        const SizedBox(width: 5),
        Expanded(child: Text(
          usingPartial
              ? '已計價 ${fvText(aggregate['reference_priced_symbol_count'])}/${fvText(aggregate['reference_total_symbol_count'])} 檔 · 其餘未包含'
              : usingReference
                  ? '參考報價日 ${fvRows(aggregate['reference_price_dates']).join('／')} · 非正式收盤總額'
                  : '估值日 ${fvText(aggregate['valuation_date'])} · '
                '狀態 ${withheld ? '完整總額暫不發布' : legacy.uiLabel(aggregate['valuation_status'] ?? aggregate['aggregate_status'] ?? 'partial')}',
          style: const TextStyle(color: fvMuted, fontSize: 11))),
      ]),
      if (withheld && !usingReference && !usingPartial && aggregate['priced_symbol_count'] != null)
        Text(
          '已計價小計 ${fvText(aggregate['currency'])} '
          '${legacy.accountingNumber(aggregate['priced_market_value'])} '
          '· ${fvText(aggregate['priced_symbol_count'])} 檔（非完整總市值）',
          style: const TextStyle(color: fvMuted, fontSize: 11),
        ),
      Text('ledger v${fvText(aggregate['ledger_version'])}',
        style: const TextStyle(color: fvMuted, fontSize: 10)),
      ]),
    ),
  );

  Widget _compactMetric(String title, String value,
      {required String note, required Color color}) =>
    Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      Text(title, style: const TextStyle(color: fvMuted, fontSize: 12)),
      const SizedBox(height: 5),
      Text(value, maxLines: 2, overflow: TextOverflow.ellipsis,
        style: TextStyle(color: color, fontSize: 16, fontWeight: FontWeight.w800)),
      Text(note, maxLines: 1, overflow: TextOverflow.ellipsis,
        style: TextStyle(color: color, fontSize: 12, fontWeight: FontWeight.w600)),
    ]);

  Widget pnlComparison(List<dynamic> rows, Map<String, dynamic> aggregate) {
    // Presentation-only scaling of published owner-scoped per-position PnL.
    // Do not create a portfolio aggregate or cross valuation checkpoints.
    final date = fvText(aggregate['valuation_date'], missing: '');
    final currency = fvText(aggregate['currency'], missing: '');
    if (date.isEmpty || currency.isEmpty || aggregate['aggregate_status'] == 'withheld') {
      return const SizedBox.shrink();
    }
    final items = <Map<String, dynamic>>[];
    for (final raw in rows) {
      final row = fvMap(raw);
      final pnl = fvNumber(row['unrealized_pnl']);
      if (pnl == null || !pnl.isFinite ||
          fvText(row['valuation_date'], missing: '') != date ||
          fvText(row['currency'], missing: '') != currency) continue;
      items.add(row);
    }
    if (items.isEmpty) return const SizedBox.shrink();
    items.sort((a, b) =>
      fvNumber(b['unrealized_pnl'])!.abs().compareTo(fvNumber(a['unrealized_pnl'])!.abs()));
    final largest = fvNumber(items.first['unrealized_pnl'])!.abs();
    return fvPanel(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      const Row(children: [
        Icon(Icons.bar_chart_rounded, color: fvTeal, size: 20),
        SizedBox(width: 8),
        Expanded(child: Text('各持股未實現損益對照',
          style: TextStyle(color: fvInk, fontWeight: FontWeight.w800))),
      ]),
      const SizedBox(height: 5),
      Text('同一估值日 $date · $currency · 長度相對最大單檔',
          style: const TextStyle(color: fvMuted, fontSize: 11)),
      const SizedBox(height: 10),
      for (final row in items.take(5)) ...[
        Row(children: [
          Expanded(child: Text(legacy.stockDisplayName(row),
            maxLines: 1, overflow: TextOverflow.ellipsis,
            style: const TextStyle(color: fvInk, fontSize: 12))),
          const SizedBox(width: 8),
          Text(legacy.accountingNumber(row['unrealized_pnl']),
            style: TextStyle(color: fvSignedColor(row['unrealized_pnl']),
                fontWeight: FontWeight.w800, fontSize: 12)),
        ]),
        const SizedBox(height: 5),
        LayoutBuilder(builder: (context, bounds) {
          final factor = largest > 0
              ? fvNumber(row['unrealized_pnl'])!.abs() / largest : 0.0;
          return Align(alignment: Alignment.centerLeft, child: Container(
            key: Key('holding-comparison-${fvText(row['symbol'])}'),
            width: (bounds.maxWidth * factor).clamp(2.0, bounds.maxWidth),
            height: 7,
            decoration: BoxDecoration(
              color: fvSignedColor(row['unrealized_pnl']),
              borderRadius: BorderRadius.circular(5),
            ),
          ));
        }),
        const SizedBox(height: 10),
      ],
    ]));
  }



  // Compact four-column holdings list: one visual row per symbol.
  // Exact published numbers stay intact; FittedBox only scales unusually
  // wide values within their own cell instead of wrapping the whole card.
  Widget holdings(List<dynamic> positions) {
    if (positions.isEmpty) {
      return fvBoundedState('目前無持股或持股資料尚未取得');
    }
    final sorted = positions.map(fvMap).toList();
    num magnitude(Map<String, dynamic> row) =>
        (fvNumber(row['day_change_amount']) ?? 0).abs();
    sorted.sort((a, b) => magnitude(b).compareTo(magnitude(a)));

    // All three rows (column labels, main figures, secondary details) share
    // the exact same proportions and minimum content gutters. A single Row of
    // independent two-line Columns let cost and daily change visually collide.
    Widget gridCell(Widget child, int flex, {
      bool first = false,
      bool last = false,
    }) => Expanded(
      flex: flex,
      child: Padding(
        padding: EdgeInsets.only(
          left: first ? 0 : 3,
          right: last ? 0 : 3,
        ),
        child: child,
      ),
    );

    Widget heading(String label, int flex, {
      bool first = false,
      bool last = false,
    }) => gridCell(
      Text(label,
        maxLines: 1, overflow: TextOverflow.ellipsis,
        textAlign: first ? TextAlign.left : TextAlign.end,
        style: const TextStyle(color: fvMuted, fontSize: 13,
            fontWeight: FontWeight.w700)),
      flex, first: first, last: last,
    );

    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Padding(
        key: const Key('ledger-holdings-single-row-header'),
        padding: const EdgeInsets.fromLTRB(9, 0, 9, 8),
        child: Row(children: [
          heading('股票', 25, first: true),
          heading('現價', 23),
          heading('當日損益', 25),
          heading('總損益', 27, last: true),
        ]),
      ),
      for (final (index, row) in sorted.indexed) ...[
        Builder(builder: (context) {
          final symbol = fvText(row['symbol']);
          final name = fvText(row['stock_name'], missing: symbol);
          final reference = row['price_status'] == 'stale' &&
              row['reference_eligible'] == true;
          final valid = (row['price_status'] == 'available' || reference) &&
              row['day_change_amount'] != null &&
              row['change_percent'] != null;
          final hasPnl = (row['price_status'] == 'available' || reference) &&
              row['unrealized_pnl'] != null;
          final missingReason =
              legacy.portfolioMissingReasonLabel(row['missing_reason']);
          final dailyPriceDelta = fvNumber(row['change']);
          final hasDailyPriceDelta = valid && dailyPriceDelta != null &&
              dailyPriceDelta.isFinite;
          // Price movement is per share; the larger figure below remains
          // the existing owner-level daily unrealized PnL estimate.
          final dailyPercent = fvNumber(row['change_percent']);
          final dailyMove = hasDailyPriceDelta && dailyPercent != null &&
                  dailyPercent.isFinite
              ? '${legacy.accountingNumber(dailyPriceDelta.abs(), decimals: 2)}'
                  '（${(dailyPercent.abs() * 100).toStringAsFixed(2)}%）'
              : valid ? '增減缺值' : '待行情';

          // Keep the large PnL figures in one horizontal row. Daily per-share
          // movement and its percent are secondary and smaller. A FittedBox
          // scales a long combined label inside its own cell without wrapping.
          Widget amount(String value, {
            required Key key,
            required Color color,
            double fontSize = 18,
          }) =>
              Align(
                alignment: Alignment.centerRight,
                child: FittedBox(
                  fit: BoxFit.scaleDown,
                  alignment: Alignment.centerRight,
                  child: Text(value, key: key,
                    maxLines: 1, softWrap: false,
                    style: TextStyle(color: color, fontSize: fontSize,
                        fontWeight: FontWeight.w800)),
                ),
              );

          return Card(
            margin: const EdgeInsets.only(bottom: 5),
            elevation: 0,
            clipBehavior: Clip.antiAlias,
            shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(12)),
            child: Ink(
              decoration: fvPastelDecoration(
                tone: !hasPnl ? FvCardTone.peach
                    : index.isEven ? FvCardTone.mint : FvCardTone.sky,
                radius: 12,
              ),
              child: InkWell(
                borderRadius: BorderRadius.circular(12),
                key: Key('holding-row-$symbol'),
                onTap: () => widget.onOpenStock?.call(symbol),
                child: Padding(
                  padding: const EdgeInsets.symmetric(
                      horizontal: 9, vertical: 9),
                  child: Column(
                    key: Key('holding-main-row-$symbol'),
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      // All primary figures occupy the SAME visual line,
                      // rather than four columns with unrelated line heights.
                      Row(
                        key: Key('holding-primary-row-$symbol'),
                        crossAxisAlignment: CrossAxisAlignment.end,
                        children: [
                          gridCell(
                            Row(children: [
                              Expanded(child: Text(name,
                                maxLines: 1, overflow: TextOverflow.ellipsis,
                                style: const TextStyle(color: fvInk,
                                    fontSize: 16.5,
                                    fontWeight: FontWeight.w800))),
                              if (reference)
                                const Tooltip(message: '非即時參考報價',
                                  child: Icon(Icons.schedule,
                                      color: fvMuted, size: 13)),
                              if (missingReason.isNotEmpty && !reference)
                                Tooltip(message: missingReason,
                                  child: const Icon(Icons.info_outline,
                                      color: fvMuted, size: 13)),
                            ]), 25, first: true),
                          gridCell(
                            Align(alignment: Alignment.centerRight,
                              child: FittedBox(
                                fit: BoxFit.scaleDown,
                                alignment: Alignment.centerRight,
                                child: fvLimitPriceText(row,
                                  legacy.accountingNumber(row['market_price'],
                                      decimals: 2, missing: '—'),
                                  key: Key('holding-latest-price-$symbol'),
                                  fontSize: 19,
                                  ordinaryColor: valid
                                      ? fvSignedColor(row['change']) : fvInk),
                              ),
                            ), 23),
                          gridCell(
                            amount(valid
                                ? legacy.accountingNumber(row['day_change_amount'])
                                : '—',
                              key: Key('holding-day-amount-$symbol'),
                              color: valid
                                  ? fvSignedColor(row['day_change_amount']) : fvMuted),
                            25),
                          gridCell(
                            amount(hasPnl
                                ? legacy.accountingNumber(row['unrealized_pnl'])
                                : '—',
                              key: Key('holding-pnl-$symbol'),
                              color: hasPnl
                                  ? fvSignedColor(row['unrealized_pnl']) : fvMuted),
                            27, last: true),
                        ],
                      ),
                      const SizedBox(height: 3),
                      // A shared secondary line preserves a real horizontal
                      // gutter even for long shares, costs or daily % values.
                      Row(
                        key: Key('holding-secondary-row-$symbol'),
                        crossAxisAlignment: CrossAxisAlignment.end,
                        children: [
                          gridCell(
                            Align(alignment: Alignment.centerLeft,
                              child: FittedBox(
                                fit: BoxFit.scaleDown,
                                alignment: Alignment.centerLeft,
                                child: Text(
                                  '${legacy.accountingNumber(row['shares'])} 股',
                                  key: Key('holding-shares-$symbol'),
                                  maxLines: 1, softWrap: false,
                                  style: const TextStyle(
                                      color: fvMuted, fontSize: 12),
                                ),
                              ),
                            ), 25, first: true),
                          gridCell(
                            Align(alignment: Alignment.centerRight,
                              child: FittedBox(
                                fit: BoxFit.scaleDown,
                                alignment: Alignment.centerRight,
                                child: Text(
                                  '成本 ${legacy.accountingNumber(row['average_cost'], decimals: 2)}',
                                  key: Key('holding-cost-$symbol'),
                                  maxLines: 1, softWrap: false,
                                  style: const TextStyle(
                                      color: fvMuted, fontSize: 11.5),
                                ),
                              ),
                            ), 23),
                          gridCell(
                            Tooltip(
                              message: '每股當日漲跌點數（漲跌幅），非整筆持股損益',
                              child: amount(dailyMove,
                                key: Key('holding-daily-change-$symbol'),
                                fontSize: 12,
                                color: hasDailyPriceDelta
                                    ? fvSignedColor(dailyPriceDelta) : fvMuted),
                            ), 25),
                          gridCell(
                            amount(hasPnl
                                ? legacy.portfolioReturnLabel(row['unrealized_return'])
                                : '待估值',
                              key: Key('holding-return-$symbol'),
                              color: hasPnl
                                  ? fvSignedColor(row['unrealized_return']) : fvMuted),
                            27, last: true),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
            ),
          );
        }),
      ],
      const Padding(padding: EdgeInsets.fromLTRB(6, 4, 6, 10),
        child: Text('當日損益為價格變動估計，非實際交易損益；點選個股查看完整明細。',
          style: TextStyle(color: fvMuted, fontSize: 12))),
    ]);
  }

  String realizedPnlLabel(Map<String, dynamic>? row) {
    if (row == null) return '已實現損益 資料不足';
    final currency = fvText(row['currency'], missing: 'TWD');
    return '已實現損益 $currency ${legacy.accountingNumber(row['realized_pnl'], missing: '資料不足')}';
  }

  String annualRealizedPnlLabel(dynamic raw, List<dynamic> history) {
    if (raw == null) return '年度已實現損益 資料不足';
    final rows = fvRows(raw);
    if (rows.isEmpty) {
      return history.isEmpty ? '年度已實現損益 0' : '年度已實現損益 資料不足';
    }
    if (rows.length > 1) return '年度已實現損益 多幣別';
    return '年度${realizedPnlLabel(fvMap(rows.first))}';
  }

  Widget recordTile(Map<String, dynamic> row, int index) {
    final quantity = row['shares'] != null && row['price'] != null
        ? ' · ${legacy.accountingNumber(row['shares'])} 股 × ${legacy.accountingNumber(row['price'], decimals: 2)}'
        : '';
    return Material(color: fvDatedRowColor(index), child: ListTile(
      contentPadding: EdgeInsets.zero,
      dense: true,
      title: Text(
        '${legacy.uiLabel(row['event_type'])} · ${legacy.stockDisplayName(row)}',
      ),
      subtitle: Text('${fvText(row['trade_date'])}$quantity'),
      trailing: row['event_id'] != null && row['record_version'] != null
          ? Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                IconButton(
                  tooltip: '建立更正',
                  visualDensity: VisualDensity.compact,
                  icon: const Icon(Icons.edit_note),
                  onPressed: () => correctTrade(row),
                ),
                IconButton(
                  tooltip: '刪除交易',
                  visualDensity: VisualDensity.compact,
                  icon: const Icon(Icons.delete_outline),
                  color: Theme.of(context).colorScheme.error,
                  onPressed: () => deleteTrade(row),
                ),
              ],
            )
          : null,
    ));
  }

  Widget recordGroup({
    required Key key,
    required String title,
    required String realized,
    required Object? realizedAmount,
    required List<Map<String, dynamic>> events,
  }) =>
      fvPanel(
        padding: EdgeInsets.zero,
        child: ExpansionTile(
          key: key,
          initiallyExpanded: false,
          tilePadding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
          childrenPadding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          title: Text(
            title,
            style: const TextStyle(
              color: fvInk,
              fontSize: 16,
              fontWeight: FontWeight.w800,
            ),
          ),
          subtitle: Text(
            realized,
            style: TextStyle(
              color: realizedAmount == null
                  ? fvMuted
                  : fvSignedColor(realizedAmount),
              fontWeight: FontWeight.w700,
            ),
          ),
          children: [
            if (events.isEmpty)
              const Padding(
                padding: EdgeInsets.only(bottom: 10),
                child: Align(
                  alignment: Alignment.centerLeft,
                  child: Text(
                    '目前沒有可顯示的交易明細',
                    style: TextStyle(color: fvMuted, fontSize: 12),
                  ),
                ),
              )
            else
              for (final (index, row) in events.indexed) recordTile(row, index),
          ],
        ),
      );

  Widget records(
    List<dynamic> history,
    List<dynamic> monthly,
    List<dynamic> symbolSummary,
  ) {
    final effective = fvNewestRows(legacy.effectiveLedgerEvents(history),
      fields: const ['trade_date'], recentOnly: yearFilter >= DateTime.now().year - 1);
    if (effective.isEmpty && monthly.isEmpty && symbolSummary.isEmpty) {
      return fvBoundedState('本年度尚無交易紀錄');
    }
    final summaries = <int, Map<String, dynamic>>{};
    for (final item in monthly) {
      final row = fvMap(item);
      summaries[fvInt(row['month'])] = row;
    }
    final months = <int>{...summaries.keys};
    for (final item in effective) {
      final row = fvMap(item);
      final day = DateTime.tryParse(fvText(row['trade_date'], missing: ''));
      if (day != null) months.add(day.month);
    }
    final orderedMonths = months.toList()
      ..sort((left, right) => right.compareTo(left));

    final symbolSummaries = <String, Map<String, dynamic>>{};
    for (final item in symbolSummary) {
      final row = fvMap(item);
      final symbol = fvText(row['symbol'], missing: '');
      if (symbol.isNotEmpty) symbolSummaries[symbol] = row;
    }
    final symbols = <String>{...symbolSummaries.keys};
    for (final item in effective) {
      final symbol = fvText(fvMap(item)['symbol'], missing: '');
      if (symbol.isNotEmpty) symbols.add(symbol);
    }
    final orderedSymbols = symbols.toList()..sort();

    return Column(
      children: [
        Align(
          alignment: Alignment.centerLeft,
          child: SegmentedButton<int>(
            key: const Key('ledger-record-grouping'),
            style: SegmentedButton.styleFrom(foregroundColor: fvInk,
              selectedForegroundColor: Colors.white, selectedBackgroundColor: fvTeal),
            segments: const [
              ButtonSegment(value: 0, label: Text('按月份')),
              ButtonSegment(value: 1, label: Text('按個股')),
            ],
            selected: {recordGrouping},
            onSelectionChanged: (value) =>
                setState(() => recordGrouping = value.first),
            showSelectedIcon: false,
          ),
        ),
        const SizedBox(height: 12),
        if (recordGrouping == 0)
          for (final month in orderedMonths)
            recordGroup(
              key: Key('ledger-month-$month'),
              title: '$yearFilter 年 $month 月',
              realized: realizedPnlLabel(summaries[month]),
              realizedAmount: summaries[month]?['realized_pnl'],
              events: effective.where((item) {
                final row = fvMap(item);
                final day =
                    DateTime.tryParse(fvText(row['trade_date'], missing: ''));
                return day?.month == month;
              }).map(fvMap).toList(),
            ),
        if (recordGrouping == 1)
          for (final symbol in orderedSymbols)
            Builder(builder: (context) {
              final summary = symbolSummaries[symbol];
              final symbolEvents = effective
                  .where((item) =>
                      fvText(fvMap(item)['symbol'], missing: '') == symbol)
                  .map(fvMap)
                  .toList();
              final display = summary ??
                  (symbolEvents.isEmpty
                      ? <String, dynamic>{'symbol': symbol}
                      : symbolEvents.first);
              return recordGroup(
                key: Key('ledger-symbol-$symbol'),
                title: legacy.stockDisplayName(display),
                realized: realizedPnlLabel(summary),
                realizedAmount: summary?['realized_pnl'],
                events: symbolEvents,
              );
            }),
      ],
    );
  }

  Widget lazySection(
    Future<List<dynamic>>? future,
    String loading,
    Widget Function(List<dynamic>) builder,
  ) {
    if (future == null) return fvBoundedState(loading);
    return FutureBuilder<List<dynamic>>(
      future: future,
      builder: (context, snapshot) {
        if (snapshot.connectionState != ConnectionState.done) {
          return fvBoundedState(loading);
        }
        if (snapshot.hasError || snapshot.data == null) {
          return fvBoundedState('紀錄摘要暫時無法讀取，請按右上角重新整理');
        }
        return builder(snapshot.data!);
      },
    );
  }

  @override
  Widget build(BuildContext context) => ColoredBox(
        color: fvCanvas,
        child: SafeArea(
          bottom: false,
          child: FutureBuilder<List<dynamic>>(
            future: coreData,
            builder: (context, snapshot) {
              final values = snapshot.data ?? const [null, null];
              final summary = fvRows(values[0]);
              final canonicalPositions = fvRows(values[1]);
              final currentPnl = fvRows(deferredCore == null ? null : deferredCore![0]);
              final loadedRecalcStatus = deferredCore != null && deferredCore![1] is Map
                  ? Map<String, dynamic>.from(deferredCore![1] as Map)
                  : <String, dynamic>{'status': 'IDLE', 'can_retry': false};
              final effectiveRecalcStatus = recalcStatus ?? loadedRecalcStatus;
              if (recalcStatus == null && recalcActive(loadedRecalcStatus)) {
                WidgetsBinding.instance.addPostFrameCallback((_) {
                  if (!mounted || recalcStatus != null) return;
                  setState(() => recalcStatus = loadedRecalcStatus);
                  startRecalcPolling();
                });
              }
              final quotePositions = section == 0 && intraday != null
                  ? fvRows(intraday!['positions'])
                  : const <dynamic>[];
              final positions = section == 0 && intraday != null
                  ? quotePositions
                  : canonicalPositions;
              final quoteSummary = section == 0 && intraday != null
                  ? fvRows(intraday!['items'])
                  : const <dynamic>[];
              final aggregate = section == 0 && intraday != null
                  ? (quoteSummary.isEmpty
                      ? <String, dynamic>{}
                      : <String, dynamic>{
                          ...fvMap(quoteSummary.first),
                          'ledger_version': intraday!['ledger_version'],
                        })
                  : summary.isEmpty
                      ? <String, dynamic>{}
                      : fvMap(summary.first);
              final assets = section == 0 && intraday != null
                  ? intraday!
                  : values.length > 2 ? fvMap(values[2]) : <String, dynamic>{};
              final coreLoading =
                  snapshot.connectionState != ConnectionState.done;
              final withheld = aggregate['aggregate_status'] == 'withheld';
              final usingReference = withheld &&
                  aggregate['reference_status'] == 'available' &&
                  aggregate['reference_market_value'] != null;
              final usingPartial = withheld && !usingReference &&
                  (fvNumber(aggregate['reference_priced_symbol_count']) ?? 0) > 0 &&
                  aggregate['reference_priced_market_value'] != null;
              final currency = fvText(aggregate['currency'], missing: 'TWD');
              final marketValue = usingReference
                  ? summaryMoney(currency, aggregate['reference_market_value'])
                  : usingPartial
                      ? summaryMoney(currency, aggregate['reference_priced_market_value'])
                  : withheld ? '總額暫不發布'
                  : aggregate.isEmpty ? (coreLoading ? '載入中' : '資料不足')
                  : summaryMoney(currency, aggregate['market_value']);
              final unrealized = usingReference
                  ? summaryMoney(currency, aggregate['reference_unrealized_pnl'])
                  : usingPartial
                      ? summaryMoney(currency, aggregate['reference_priced_unrealized_pnl'])
                  : withheld ? '總額暫不發布'
                  : aggregate.isEmpty ? (coreLoading ? '載入中' : '資料不足')
                  : summaryMoney(currency, aggregate['unrealized_pnl']);
              final dayAmount = aggregate['day_change_amount'];
              final dayPriced = fvInt(aggregate['day_priced_symbol_count']);
              final dayMissing = fvRows(aggregate['day_unpriced_symbols']).length;
              final dayComplete =
                  aggregate['day_change_status'] == 'available' && dayAmount != null;
              // API deliberately withholds an incomplete portfolio total, but
              // publishes a separate, truthfully labelled priced subtotal.
              final shownDayAmount = dayComplete
                  ? dayAmount
                  : dayPriced > 0 ? aggregate['priced_day_change_amount'] : null;
              final dayTotal = aggregate.isEmpty
                  ? (coreLoading ? '載入中' : '資料不足')
                  : shownDayAmount != null
                      ? summaryMoney(currency, shownDayAmount) : '待行情';
              final dailyNote = dayComplete
                  ? '行情日 ${fvText(aggregate['day_change_date'])}'
                  : dayPriced > 0 && shownDayAmount != null
                      ? '部分 $dayPriced/${dayPriced + dayMissing} 檔 · 不含缺價'
                      : '前收盤價或當日報價不足';
              final unrealizedReturn = usingReference
                  ? legacy.portfolioReturnLabel(aggregate['reference_unrealized_return'])
                  : usingPartial
                      ? legacy.portfolioReturnLabel(aggregate['reference_priced_unrealized_return'])
                  : withheld
                      ? '總額暫不發布'
                  : aggregate.isEmpty
                      ? coreLoading
                          ? '載入中'
                          : '資料不足'
                      : legacy.portfolioReturnLabel(
                          aggregate['unrealized_return'],
                        );
              final pnlUnavailable = deferredCore == null || deferredCore![0] == null;
              final ytd = !pnlRequestFinished
                  ? '載入中'
                  : pnlUnavailable
                      ? '資料不足'
                      : currentPnl.isNotEmpty
                      ? currentPnl.length == 1
                          ? summaryMoney(fvText(fvMap(currentPnl.first)['currency'], missing: 'TWD'), fvMap(currentPnl.first)['realized_pnl'])
                          : '多幣別'
                      : '0.0 萬元';
              final ytdAmount = currentPnl.length == 1
                  ? fvMap(currentPnl.first)['realized_pnl']
                  : null;
              final affected = fvRows(aggregate['affected_symbols']);

              final scrollContent = ListView(
                key: const Key('final-ledger-scroll'),
                padding: const EdgeInsets.fromLTRB(18, 18, 18, 110),
                children: [
                  const SizedBox(height: 12),
                  Row(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Expanded(
                        child: fvPageTitle(
                          context,
                          '持股／記帳',
                          subtitle: '持股、交易與正式報表使用同一資料語意',
                        ),
                      ),
                      IconButton(
                        onPressed: reload,
                        tooltip: '重新整理',
                        icon: const Icon(Icons.refresh, color: fvTeal),
                      ),
                    ],
                  ),
                  if (section == 0) ...[
                    TaiexMarketCard(
                      api: widget.api,
                      active: widget.active && section == 0,
                      clock: widget.now,
                      keyPrefix: 'ledger',
                    ),
                    const SizedBox(height: 10),
                    assetOverview(assets),
                    PendingDividendsBanner(
                      pendingCount: fvInt(pendingDividends?['pending_count']),
                      items: fvRows(pendingDividends?['items']),
                      onReview: openPendingDividends,
                    ),
                  ],
                  if (section == 0 && !coreLoading &&
                      values.length > 1 && values[1] != null &&
                      positions.isEmpty)
                    Card(
                      child: Padding(
                        padding: const EdgeInsets.all(14),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            const Text('尚未建立持股', style: TextStyle(
                              color: fvInk, fontSize: 15, fontWeight: FontWeight.w700)),
                            const Text('可先設定現金，再新增第一筆買進交易；不需要先加入關注股。'),
                            const SizedBox(height: 8),
                            FilledButton.icon(
                              key: const Key('ledger-first-trade'),
                              onPressed: addTrade,
                              icon: const Icon(Icons.add),
                              label: const Text('新增第一筆交易'),
                            ),
                          ],
                        ),
                      ),
                    ),
                  if (section == 0) metricGrid(
                    marketValue: marketValue,
                    daily: dayTotal,
                    dailyNote: dailyNote,
                    dailyAmount: shownDayAmount,
                    unrealized: unrealized,
                    unrealizedReturn: unrealizedReturn,
                    ytd: ytd,
                    unrealizedAmount: usingReference
                        ? aggregate['reference_unrealized_pnl']
                        : usingPartial ? aggregate['reference_priced_unrealized_pnl']
                        : aggregate['unrealized_pnl'],
                    unrealizedReturnAmount: usingReference
                        ? aggregate['reference_unrealized_return']
                        : usingPartial ? aggregate['reference_priced_unrealized_return']
                        : aggregate['unrealized_return'],
                    ytdAmount: ytdAmount,
                    aggregate: aggregate,
                    withheld: withheld,
                    usingReference: usingReference,
                    usingPartial: usingPartial,
                  ),
                  // Recalculation is an explicit Owner action, even when annual totals are ready.
                  // Do not hide the only manual recovery path behind YTD missingness.
                  if (section == 0) ...[
                    Align(
                      alignment: Alignment.centerLeft,
                      child: OutlinedButton.icon(
                        key: const Key('recalculate-pnl'),
                        onPressed: pnlRecalcBusy ? null : recalculatePnl,
                        icon: const Icon(Icons.calculate_outlined, size: 18),
                        label: Text(
                          pnlRecalcBusy
                              ? '計算中'
                              : effectiveRecalcStatus['status'] == 'FAILED' ||
                                        effectiveRecalcStatus['status'] == 'CANCELLED'
                                  ? '重新嘗試'
                                  : '重新計算年度損益',
                        ),
                      ),
                    ),
                    if (recalcLabel(effectiveRecalcStatus).isNotEmpty)
                      Padding(
                        padding: const EdgeInsets.only(top: 6),
                        child: Text(
                          recalcLabel(effectiveRecalcStatus),
                          key: const Key('recalculate-pnl-status'),
                          style: TextStyle(
                            color: effectiveRecalcStatus['status'] == 'FAILED'
                                ? Theme.of(context).colorScheme.error
                                : fvMuted,
                            fontSize: 12,
                          ),
                        ),
                      ),
                  ],
                  if (section == 0 && withheld)
                    Padding(
                      padding: const EdgeInsets.symmetric(vertical: 5),
                      child: Row(children: [
                        const Icon(Icons.info_outline, size: 15, color: fvMuted),
                        const SizedBox(width: 5),
                        Expanded(child: Text(
                          usingPartial
                            ? '目前顯示已計價部分，缺價持股不包含於小計。'
                            : usingReference
                                ? '以下為最近有效報價估算，正式結算待同步。'
                                : '暫無合格報價 · ${affected.length} 檔需確認。',
                          maxLines: 2, overflow: TextOverflow.ellipsis,
                          style: const TextStyle(color: fvMuted, fontSize: 11),
                        )),
                      ]),
                    ),
                  const SizedBox(height: 12),
                  if (section == 0) ...[
                    pnlComparison(positions, aggregate),
                    fvSectionTitle(context, '持股'),
                    Wrap(
                      spacing: 8,
                      runSpacing: 8,
                      children: [
                        OutlinedButton.icon(
                          onPressed: quoteBusy
                              ? null
                              : () => refreshQuotes(force: true),
                          icon: const Icon(Icons.refresh, size: 18),
                          label: Text(
                            quoteBusy ? '更新中' : '更新持股股價',
                          ),
                        ),
                        FilledButton.icon(
                          onPressed: addTrade,
                          icon: const Icon(Icons.add, size: 18),
                          label: const Text('新增交易'),
                          style: FilledButton.styleFrom(
                            backgroundColor: fvTeal,
                          ),
                        ),
                      ],
                    ),
                    if (intraday != null) ...[
                      const SizedBox(height: 8),
                      Text(
                        holdingsQuoteStatusCaption(intraday!, taipeiNow),
                        style: const TextStyle(
                          color: fvMuted,
                          fontSize: 11,
                        ),
                      ),
                    ],
                    if (quoteError != null) ...[
                      const SizedBox(height: 8),
                      fvBoundedState(quoteError!),
                    ],
                    const SizedBox(height: 8),
                    if (coreLoading && intraday == null)
                      fvBoundedState('持股資料載入中')
                    else
                      holdings(positions),
                  ],
                  if (section == 1) ...[
                    fvSectionTitle(
                      context,
                      '紀錄',
                      trailing: '$yearFilter 年',
                    ),
                    lazySection(sectionData, '紀錄載入中', (detail) {
                      final history =
                          fvRows(detail.isNotEmpty ? detail[0] : null);
                      final monthly =
                          fvRows(detail.length > 1 ? detail[1] : null);
                      final symbolSummary =
                          fvRows(detail.length > 2 ? detail[2] : null);
                      final annualPnl = detail.length > 3 ? detail[3] : null;
                      return Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Wrap(
                            spacing: 10,
                            runSpacing: 8,
                            crossAxisAlignment: WrapCrossAlignment.center,
                            children: [
                              yearSelector(),
                              fvTag(
                                annualRealizedPnlLabel(annualPnl, history),
                                color: fvRows(annualPnl).length == 1
                                    ? fvSignedColor(
                                        fvMap(fvRows(annualPnl).first)['realized_pnl'],
                                      )
                                    : null,
                              ),
                              OutlinedButton.icon(
                                key: const Key('scan-historical-dividends'),
                                onPressed: dividendScanBusy ? null : scanHistoricalDividends,
                                icon: const Icon(Icons.savings_outlined, size: 18),
                                label: Text(dividendScanBusy ? '掃描中' : '掃描歷史股利'),
                              ),
                            ],
                          ),
                          const SizedBox(height: 10),
                          PendingDividendsBanner(
                            pendingCount: fvInt(pendingDividends?['pending_count']),
                            items: fvRows(pendingDividends?['items']),
                            onReview: openPendingDividends,
                          ),
                          records(history, monthly, symbolSummary),
                        ],
                      );
                    }),
                  ],
                  if (section == 2) ...[
                    fvSectionTitle(context, '持股變化',
                      trailing: '市值占比／市值與成本走勢'),
                    const SizedBox(height: 8),
                    if (coreLoading)
                      fvBoundedState('持股資料載入中')
                    else
                      FvPortfolioReport(
                        key: const ValueKey('portfolio-report-v2'),
                        api: widget.api,
                        snapshot: values.length > 2 &&
                                fvMap(values[2])['positions'] is List
                            ? fvMap(values[2])
                            : <String, dynamic>{
                                'positions': canonicalPositions,
                                'items': summary,
                                if (values.length > 2 && fvMap(values[2])['cash'] != null)
                                  'cash': fvMap(values[2])['cash'],
                                if (values.length > 2 && fvMap(values[2])['total_asset_value'] != null)
                                  'total_asset_value': fvMap(values[2])['total_asset_value'],
                                if (values.length > 2 && fvMap(values[2])['asset_status'] != null)
                                  'asset_status': fvMap(values[2])['asset_status'],
                              },
                      ),
                  ],
                ],
              );
              return Column(children: [
                Padding(padding: const EdgeInsets.fromLTRB(18, 8, 18, 0), child: SegmentedButton<int>(
                    style: SegmentedButton.styleFrom(foregroundColor: fvInk,
                      selectedForegroundColor: Colors.white, selectedBackgroundColor: fvTeal),
                    segments: const [
                      ButtonSegment(value: 0, label: Text('持股')),
                      ButtonSegment(value: 1, label: Text('紀錄')),
                      ButtonSegment(value: 2, label: Text('報表')),
                    ],
                    selected: {section},
                    onSelectionChanged: (value) {
                      final next = value.first;
                      widget.api.usage.select('journal');
                      quoteGeneration++;
                      quoteBusy = false;
                      quoteTimer?.cancel();
                      setState(() {
                        section = next;
                        sectionData =
                            next == 0 ? null : loadSection(next, yearFilter);
                      });
                      if (next == 0) {
                        WidgetsBinding.instance.addPostFrameCallback((_) {
                          if (mounted) startQuotes();
                        });
                      }
                    },
                    showSelectedIcon: false,
                  )),
                Expanded(child: Center(child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 940),
                  child: scrollContent,
                ))),
              ]);
            },
          ),
        ),
      );
}
