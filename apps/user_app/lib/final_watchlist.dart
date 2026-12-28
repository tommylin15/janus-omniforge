import 'dart:async';

import 'package:flutter/material.dart';

import 'final_perf.dart';
import 'final_visual_common.dart';
import 'main.dart' as legacy;
import 'stock_technical_summary.dart' show fvCleanBg, fvCleanCardBorder, fmtIsoMonthDay;

class FinalWatchlistPage extends StatefulWidget {
  const FinalWatchlistPage(
    this.api, {
    this.onOpenStock,
    this.active = true,
    this.refreshToken = 0,
    super.key,
  });

  final legacy.Api api;
  final ValueChanged<String>? onOpenStock;
  final bool active;
  final int refreshToken;

  @override
  State<FinalWatchlistPage> createState() => _FinalWatchlistPageState();
}

class _FinalWatchlistPageState extends State<FinalWatchlistPage>
    with WidgetsBindingObserver {
  late Future<dynamic> data;
  dynamic lastGoodData;
  int loadGeneration = 0;
  Future<dynamic>? pendingLoad;
  Timer? quoteTimer;
  bool foreground = true;
  bool managing = false;
  bool quoteBusy = false;
  bool cardWallMode = true; // 預設 2 欄暗色卡片牆（對照附圖）
  String poolFilter = 'ALL'; // 'ALL' | 'A' | 'B' | 'C' | 'HELD'

  bool get marketHours {
    final taipei = DateTime.now().toUtc().add(const Duration(hours: 8));
    final minutes = taipei.hour * 60 + taipei.minute;
    return taipei.weekday <= 5 && minutes >= 540 && minutes < 810;
  }

  bool get quotesActive =>
      widget.active &&
      foreground &&
      (ModalRoute.of(context)?.isCurrent ?? true);

  @override
  void initState() {
    super.initState();
    // Avoid triggering the GET -> BackgroundTasks quote refresh while this
    // IndexedStack tab has never been opened.
    data = widget.active ? _load() : Future<dynamic>.value(null);
    WidgetsBinding.instance.addObserver(this);
    foreground = WidgetsBinding.instance.lifecycleState == null ||
        WidgetsBinding.instance.lifecycleState == AppLifecycleState.resumed;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) _startQuoteTimer();
    });
  }

  void _startQuoteTimer() {
    quoteTimer?.cancel();
    if (quotesActive && marketHours) {
      quoteTimer = Timer.periodic(const Duration(seconds: 15), (_) {
        if (!quotesActive || !marketHours) {
          quoteTimer?.cancel();
        } else {
          unawaited(refreshLiveQuotes(silent: true));
        }
      });
    }
  }

  Future<void> refreshLiveQuotes({bool silent = false}) async {
    if (quoteBusy || (silent && lastGoodData == null)) return;
    setState(() => quoteBusy = true);
    try {
      final response = await widget.api
          .post('/api/v1/me/watchlist/quotes/refresh', const {})
          .timeout(const Duration(seconds: 28));
      if (!mounted) return;
      setState(() {
        lastGoodData = response;
        data = Future<dynamic>.value(response);
      });
    } catch (_) {
      if (mounted && !silent) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('報價暫時無法更新，保留上次有效資料')),
        );
      }
    } finally {
      if (mounted) {
        setState(() => quoteBusy = false);
      }
    }
  }

  @override
  void didUpdateWidget(FinalWatchlistPage oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (!identical(oldWidget.api, widget.api)) {
      // Owner/API token transitions must never reuse another owner's snapshot.
      lastGoodData = null;
      poolFilter = 'ALL';
      managing = false;
      data = widget.active ? _load(force: true) : Future<dynamic>.value(null);
      return;
    }
    if (oldWidget.refreshToken != widget.refreshToken && widget.active) {
      data = _load(force: true);
    }
    if (oldWidget.active != widget.active) {
      if (widget.active) {
        reload(force: false);
        _startQuoteTimer();
      } else {
        quoteTimer?.cancel();
      }
    }
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    foreground = state == AppLifecycleState.resumed;
    if (foreground) {
      if (widget.active) {
        reload(force: false);
        _startQuoteTimer();
      }
    } else {
      quoteTimer?.cancel();
    }
  }

  @override
  void dispose() {
    quoteTimer?.cancel();
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  Future<dynamic> _load({bool force = false}) {
    if (!force && pendingLoad != null) return pendingLoad!;
    late final Future<dynamic> request;
    request = _read().whenComplete(() {
      if (identical(pendingLoad, request)) pendingLoad = null;
    });
    pendingLoad = request;
    return request;
  }

  Future<dynamic> _read() async {
    final generation = ++loadGeneration;
    final stopwatch = Stopwatch()..start();
    try {
      final response = await widget.api
          .get('/api/v1/me/watchlist')
          .timeout(const Duration(seconds: 25));
      if (generation != loadGeneration || !mounted) return null;
      lastGoodData = response;
      return response;
    } finally {
      stopwatch.stop();
      FinalPerf.recordCore('watchlist', stopwatch.elapsed);
    }
  }

  void reload({bool force = true}) => setState(() {
        data = _load(force: force);
      });

  Future<void> add() async {
    final query = await legacy.textDialog(
      context,
      '搜尋關注股票',
      '股票代號或中文名稱',
      confirmLabel: '搜尋',
    );
    if (query == null || query.trim().isEmpty) return;
    try {
      final result = await widget.api.get(Uri(
        path: '/api/v1/me/watchlist/search',
        queryParameters: {'q': query.trim()},
      ).toString());
      if (!mounted) return;
      final matches = fvRows(result);
      final lookupStatus =
          fvText(fvMap(result)['lookup_status'], missing: 'local');
      final emptyMessage = switch (lookupStatus) {
        'official_unavailable' => '官方 ETF 名冊暫時無法連線，請稍後重試',
        'official_not_found' => '官方台幣 ETF 名冊查無此標的，請確認代號',
        _ => '沒有符合的股票',
      };
      final symbol = await showDialog<String>(
        context: context,
        builder: (context) => SimpleDialog(
          title: const Text('選擇股票'),
          children: [
            if (matches.isEmpty)
              Padding(
                padding: const EdgeInsets.all(16),
                child: Text(emptyMessage),
              ),
            for (final item in matches)
              SimpleDialogOption(
                onPressed: () =>
                    Navigator.pop(context, fvText(fvMap(item)['symbol'])),
                child: Text(legacy.stockDisplayName(fvMap(item))),
              ),
          ],
        ),
      );
      if (symbol == null || !mounted) return;
      final target = await legacy.textDialog(context, '設定目標價', '可留空');
      await widget.api.post('/api/v1/me/watchlist', {
        'symbol': symbol,
        if (target != null && target.trim().isNotEmpty)
          'target_price': target.trim(),
      });
      reload();
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('關注已保存，分析快照將於背景更新')),
        );
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('目前無法加入關注')),
        );
      }
    }
  }

  Future<void> reorder(List<dynamic> rows, int oldIndex, int newIndex) async {
    if (newIndex > oldIndex) newIndex -= 1;
    final reordered = List<dynamic>.from(rows);
    final moved = reordered.removeAt(oldIndex);
    reordered.insert(newIndex, moved);
    var version = 0;
    for (final item in rows) {
      final value = fvInt(fvMap(item)['version']);
      if (value > version) version = value;
    }
    if (version < 1) return;
    try {
      await widget.api.put('/api/v1/me/watchlist/order', {
        'symbols': [for (final item in reordered) fvMap(item)['symbol']],
        'expected_version': version,
      });
      reload();
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('排序已保存，分析快照將於背景更新')),
        );
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('排序未更新，請重新整理')),
        );
      }
    }
  }

  Future<void> editPool(Map<String, dynamic> row) async {
    var tier = '${row['tier'] ?? 'C'}';
    var locked = row['sync_locked'] == true;
    final save = await showDialog<bool>(
      context: context,
      builder: (context) => StatefulBuilder(
        builder: (context, update) => AlertDialog(
          title: Text('${row['symbol']} 觀察池'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              DropdownButton<String>(
                value: tier,
                isExpanded: true,
                items: ['A', 'B', 'C']
                    .map((v) => DropdownMenuItem(value: v, child: Text('$v 池')))
                    .toList(),
                onChanged: (v) => update(() => tier = v!),
              ),
              CheckboxListTile(
                title: const Text('鎖定，不被週批調整'),
                value: locked,
                onChanged: (v) => update(() => locked = v!),
              ),
              if (row['tier_confirmed'] != true)
                const Text('原名單暫列C，請確認分類；不影響原資料。'),
            ],
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: const Text('取消'),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: const Text('儲存'),
            ),
          ],
        ),
      ),
    );
    if (save != true || !mounted) return;
    try {
      await widget.api.put(
        '/api/v1/me/personal-strategy/watchlist/${Uri.encodeComponent('${row['symbol']}')}',
        {'tier': tier, 'locked': locked, 'expected_version': row['version']},
      );
      reload();
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('$e')));
      }
    }
  }

  Future<void> removeSymbol(String symbol) async {
    try {
      await widget.api.delete('/api/v1/me/watchlist/${Uri.encodeComponent(symbol)}');
      reload();
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('關注已移除，分析快照將於背景更新')),
        );
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('目前無法移除關注')),
        );
      }
    }
  }

  bool _isEtfRow(Map<String, dynamic> row) {
    final kind = fvText(row['instrument_kind'], missing: '').toUpperCase();
    if (kind.contains('ETF')) return true;
    final symbol = fvText(row['symbol']).toUpperCase();
    return RegExp(r'^00\d{2,4}[A-Z]?$').hasMatch(symbol);
  }

  List<dynamic> _applyFilter(List<dynamic> allRows) {
    if (poolFilter == 'ALL') return allRows;
    if (poolFilter == 'HELD') {
      return allRows.where((r) => fvMap(r)['held'] == true).toList();
    }
    if (poolFilter == 'ETF') {
      return allRows.where((r) => _isEtfRow(fvMap(r))).toList();
    }
    return allRows.where((r) {
      final m = fvMap(r);
      return !_isEtfRow(m) && fvText(m['tier'], missing: 'C') == poolFilter;
    }).toList();
  }

  Widget _gridCell(
    Widget child,
    int flex, {
    bool first = false,
    bool last = false,
  }) =>
      Expanded(
        flex: flex,
        child: Padding(
          padding: EdgeInsets.only(
            left: first ? 0 : 3,
            right: last ? 0 : 3,
          ),
          child: child,
        ),
      );

  Widget _heading(
    String label,
    int flex, {
    bool first = false,
    bool last = false,
  }) =>
      _gridCell(
        Text(
          label,
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          textAlign: first ? TextAlign.left : TextAlign.end,
          style: const TextStyle(
            color: fvMuted,
            fontSize: 12.5,
            fontWeight: FontWeight.w700,
          ),
        ),
        flex,
        first: first,
        last: last,
      );

  Widget _tableHeader() => Padding(
        key: const Key('watchlist-single-row-header'),
        padding: EdgeInsets.fromLTRB(9, 4, managing ? 85 : 9, 6),
        child: Row(
          children: [
            _heading('股票', 28, first: true),
            _heading('現價', 24),
            _heading('漲跌', 26),
            _heading('目標價', 22, last: true),
          ],
        ),
      );

  Widget _topToolbar(int? count, {int followups = 0}) => Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Wrap(
            spacing: 8,
            runSpacing: 6,
            alignment: WrapAlignment.spaceBetween,
            crossAxisAlignment: WrapCrossAlignment.center,
            children: [
              Wrap(
                spacing: 8,
                runSpacing: 4,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  Text(
                    '關注',
                    style: Theme.of(context).textTheme.headlineMedium?.copyWith(
                          color: fvInk,
                          fontWeight: FontWeight.w800,
                          letterSpacing: -.4,
                        ),
                  ),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
                    decoration: BoxDecoration(
                      color: Colors.white,
                      borderRadius: BorderRadius.circular(999),
                      border: Border.all(color: fvCleanCardBorder),
                    ),
                    child: Text(
                      '我的關注 ${count?.toString() ?? '—'}/50',
                      style: const TextStyle(
                        color: fvInk,
                        fontSize: 12.5,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ],
              ),
              Wrap(
                spacing: 6,
                runSpacing: 4,
                crossAxisAlignment: WrapCrossAlignment.center,
                children: [
                  OutlinedButton.icon(
                    key: const Key('watch-add-button'),
                    onPressed: add,
                    style: OutlinedButton.styleFrom(
                      foregroundColor: fvTeal,
                      backgroundColor: Colors.white,
                      side: const BorderSide(color: fvCleanCardBorder),
                      visualDensity: VisualDensity.compact,
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                    ),
                    icon: const Icon(Icons.add, size: 17),
                    label: const Text('新增', style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700)),
                  ),
                  IconButton(
                    key: const Key('watch-refresh-button'),
                    tooltip: '重新更新',
                    onPressed: quoteBusy ? null : () => refreshLiveQuotes(),
                    style: IconButton.styleFrom(
                      backgroundColor: Colors.white,
                      side: const BorderSide(color: fvCleanCardBorder),
                      visualDensity: VisualDensity.compact,
                    ),
                    icon: quoteBusy
                        ? const SizedBox(
                            width: 16,
                            height: 16,
                            child: CircularProgressIndicator(strokeWidth: 2),
                          )
                        : const Icon(Icons.refresh, color: fvTeal, size: 18),
                  ),
                  IconButton(
                    key: const Key('watch-view-toggle'),
                    tooltip: cardWallMode ? '切換為清單模式' : '切換為卡片牆模式',
                    onPressed: managing ? null : () => setState(() => cardWallMode = !cardWallMode),
                    style: IconButton.styleFrom(
                      backgroundColor: Colors.white,
                      side: const BorderSide(color: fvCleanCardBorder),
                      visualDensity: VisualDensity.compact,
                    ),
                    icon: Icon(
                      cardWallMode ? Icons.view_list_rounded : Icons.grid_view_rounded,
                      color: fvInk,
                      size: 18,
                    ),
                  ),
                  TextButton(
                    key: const Key('watch-manage-toggle'),
                    onPressed: () => setState(() => managing = !managing),
                    style: TextButton.styleFrom(
                      foregroundColor: managing ? Colors.white : fvInk,
                      backgroundColor: managing ? fvTeal : Colors.white,
                      visualDensity: VisualDensity.compact,
                      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(999),
                        side: BorderSide(color: managing ? fvTeal : fvCleanCardBorder),
                      ),
                    ),
                    child: Text(
                      managing ? '完成' : '管理',
                      style: const TextStyle(fontSize: 13, fontWeight: FontWeight.w700),
                    ),
                  ),
                ],
              ),
            ],
          ),
          const SizedBox(height: 8),
          SingleChildScrollView(
            scrollDirection: Axis.horizontal,
            child: Row(
              children: [
                for (final entry in const {
                  'ALL': '全部',
                  'A': 'A 池',
                  'B': 'B 池',
                  'C': 'C 池',
                  'HELD': '已持有',
                  'ETF': 'ETF',
                }.entries)
                  Padding(
                    padding: const EdgeInsets.only(right: 6),
                    child: ChoiceChip(
                      key: Key('watch-filter-${entry.key}'),
                      label: Text(entry.value, style: const TextStyle(fontSize: 12.5)),
                      visualDensity: VisualDensity.compact,
                      materialTapTargetSize: MaterialTapTargetSize.shrinkWrap,
                      selected: poolFilter == entry.key,
                      selectedColor: const Color(0xFFDCEFF1),
                      backgroundColor: Colors.white,
                      side: BorderSide(
                        color: poolFilter == entry.key ? fvTeal : fvCleanCardBorder,
                      ),
                      onSelected: (_) => setState(() => poolFilter = entry.key),
                    ),
                  ),
                if (followups > 0)
                  fvTag('待追蹤 $followups', icon: Icons.flag_outlined),
              ],
            ),
          ),
          if (managing)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text(
                poolFilter == 'ALL'
                    ? '長按拖曳排序 · 點選右側按鈕調整觀察池或移除'
                    : '切換回「全部」即可拖曳排序',
                style: const TextStyle(color: fvMuted, fontSize: 11.5),
              ),
            )
          else
            const Padding(
              padding: EdgeInsets.only(top: 5),
              child: Text(
                '點選個股查看盤中／長期走勢與 AI 洞察；新加入可選上市／上櫃全部個股。',
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: TextStyle(color: fvMuted, fontSize: 11.5),
              ),
            ),
        ],
      );

  ({String label, IconData icon, Color iconColor, Color textColor}) _resolveSignal(
    Map<String, dynamic> row,
  ) {
    final serverTone = fvText(row['signal_tone'], missing: '');
    final serverLabel = fvText(row['signal_label'], missing: '');
    String tone = serverTone;
    if (tone.isEmpty) {
      final pctNum = fvNumber(row['change_percent']);
      if (pctNum == null) {
        tone = 'neutral';
      } else {
        final pct = pctNum * 100.0;
        if (pct >= 4.0) {
          tone = 'strong_bull';
        } else if (pct >= 1.2) {
          tone = 'bull';
        } else if (pct <= -4.0) {
          tone = 'strong_bear';
        } else if (pct <= -1.2) {
          tone = 'bear';
        } else {
          tone = 'neutral';
        }
      }
    }
    return switch (tone) {
      'strong_bull' => (
          label: serverLabel.isNotEmpty ? serverLabel : '今日強彈',
          icon: Icons.wb_sunny_rounded,
          iconColor: const Color(0xFFFF5A36),
          textColor: const Color(0xFFFF5A36),
        ),
      'bull' => (
          label: serverLabel.isNotEmpty ? serverLabel : '今日偏多',
          icon: Icons.wb_cloudy_rounded,
          iconColor: const Color(0xFFFF8A4C),
          textColor: const Color(0xFFFF7A45),
        ),
      'strong_bear' => (
          label: serverLabel.isNotEmpty ? serverLabel : '今日轉弱',
          icon: Icons.thunderstorm_rounded,
          iconColor: const Color(0xFF4CD964),
          textColor: const Color(0xFF4CD964),
        ),
      'bear' => (
          label: serverLabel.isNotEmpty ? serverLabel : '今日偏弱',
          icon: Icons.grain_rounded,
          iconColor: const Color(0xFF7BE089),
          textColor: const Color(0xFF6CD97A),
        ),
      _ => (
          label: serverLabel.isNotEmpty ? serverLabel : '今日平盤',
          icon: Icons.cloud_rounded,
          iconColor: const Color(0xFFE0E0E4),
          textColor: Colors.white,
        ),
    };
  }

  Widget? _techBiasBadge(Map<String, dynamic> row) {
    final label = fvText(row['tech_bias_label'], missing: '');
    if (label.isEmpty) return null;
    final symbol = fvText(row['symbol']);
    final tone = fvText(row['tech_bias_tone'], missing: 'neutral');
    final (bg, border, fg) = switch (tone) {
      'bull' => (
          const Color(0xFF3A1E20),
          const Color(0xFF8C363A),
          const Color(0xFFFF7A70),
        ),
      'bear' => (
          const Color(0xFF193221),
          const Color(0xFF2D6A40),
          const Color(0xFF6CD97A),
        ),
      _ => (
          const Color(0xFF2C2C33),
          const Color(0xFF45454F),
          const Color(0xFFC8C8D2),
        ),
    };
    return FittedBox(
      fit: BoxFit.scaleDown,
      child: Container(
        key: Key('watch-tech-bias-$symbol'),
        padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 1.5),
        decoration: BoxDecoration(
          color: bg,
          borderRadius: BorderRadius.circular(999),
          border: Border.all(color: border, width: 0.8),
        ),
        child: Text(
          label,
          maxLines: 1,
          softWrap: false,
          style: TextStyle(
            color: fg,
            fontSize: 10.5,
            fontWeight: FontWeight.w700,
          ),
        ),
      ),
    );
  }

  Widget _watchCardWall(List<dynamic> rows) {
    final textScale = MediaQuery.textScalerOf(context).scale(1.0).clamp(1.0, 2.2);
    return GridView.builder(
        key: const Key('watchlist-card-wall'),
        shrinkWrap: true,
        physics: const NeverScrollableScrollPhysics(),
        itemCount: rows.length,
        gridDelegate: SliverGridDelegateWithFixedCrossAxisCount(
          crossAxisCount: 2,
          crossAxisSpacing: 8,
          mainAxisSpacing: 8,
          mainAxisExtent: 148.0 * textScale,
        ),
        itemBuilder: (context, index) {
          final row = fvMap(rows[index]);
          final symbol = fvText(row['symbol']);
          final name = fvText(row['stock_name'], missing: symbol);
          final offUniverse = row['in_market'] == false;
          final priceStatus = fvText(row['price_status'], missing: 'missing');
          final stale = priceStatus == 'stale';
          final hasChange =
              (priceStatus == 'available' || priceStatus == 'persisted' || stale) &&
                  row['change'] != null &&
                  row['change_percent'] != null;
          final changeVal = fvNumber(row['change']);
          final isUp = changeVal != null && changeVal > 0;
          final isDown = changeVal != null && changeVal < 0;
          final priceColor = isUp
              ? const Color(0xFFFF5A4E)
              : isDown
                  ? const Color(0xFF4CD964)
                  : Colors.white;
          final priceText = row['market_price'] == null
              ? '—'
              : legacy.accountingNumber(row['market_price'], decimals: 2);
          final changeText = hasChange
              ? '${isUp ? '▲' : isDown ? '▼' : ''} ${changeVal!.abs().toStringAsFixed(2)}'
              : '—';
          final pctText = hasChange ? '(${fvSignedPercent(row['change_percent'])})' : '';
          final sig = _resolveSignal(row);

          return Material(
            key: ValueKey('watch-row-$symbol'),
            color: const Color(0xFF202024),
            borderRadius: BorderRadius.circular(12),
            child: InkWell(
              borderRadius: BorderRadius.circular(12),
              onTap: () => widget.onOpenStock?.call(symbol),
              child: Container(
                padding: const EdgeInsets.fromLTRB(10, 9, 10, 8),
                decoration: BoxDecoration(
                  borderRadius: BorderRadius.circular(12),
                  border: Border.all(
                    color: offUniverse
                        ? const Color(0xFFF0C987)
                        : const Color(0xFF323238),
                  ),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Text(
                      '$name $symbol',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      textAlign: TextAlign.center,
                      style: const TextStyle(
                        color: Colors.white,
                        fontSize: 13.5,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    Flexible(
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        mainAxisAlignment: MainAxisAlignment.center,
                        children: [
                          Flexible(
                            child: FittedBox(
                              fit: BoxFit.scaleDown,
                              child: Row(
                                mainAxisAlignment: MainAxisAlignment.center,
                                children: [
                                  Icon(sig.icon, color: sig.iconColor, size: 24),
                                  const SizedBox(width: 5),
                                  Text(
                                    sig.label,
                                    style: TextStyle(
                                      color: sig.textColor,
                                      fontSize: 21,
                                      fontWeight: FontWeight.w900,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          ),
                          if (_techBiasBadge(row) case final badge?) ...[
                            const SizedBox(height: 3),
                            badge,
                          ],
                        ],
                      ),
                    ),
                    Row(
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        Expanded(
                          flex: 6,
                          child: FittedBox(
                            fit: BoxFit.scaleDown,
                            alignment: Alignment.centerLeft,
                            child: Text(
                              priceText,
                              style: TextStyle(
                                color: priceColor,
                                fontSize: 18,
                                fontWeight: FontWeight.w800,
                              ),
                            ),
                          ),
                        ),
                        const SizedBox(width: 4),
                        Expanded(
                          flex: 5,
                          child: FittedBox(
                            fit: BoxFit.scaleDown,
                            alignment: Alignment.centerRight,
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.end,
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                Text(
                                  changeText,
                                  style: TextStyle(
                                    color: priceColor,
                                    fontSize: 10.5,
                                    fontWeight: FontWeight.w700,
                                  ),
                                ),
                                if (pctText.isNotEmpty)
                                  Text(
                                    pctText,
                                    style: TextStyle(
                                      color: priceColor,
                                      fontSize: 10,
                                    ),
                                  ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ),
                    if (offUniverse)
                      const Text(
                        '已退出有效名冊 · 仍保留關注',
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(
                          color: Color(0xFFF0C987),
                          fontSize: 9.5,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                  ],
                ),
              ),
            ),
          );
        },
      );
  }

  Widget _watchRowCard(Map<String, dynamic> row) {
    final symbol = fvText(row['symbol']);
    final name = fvText(row['stock_name'], missing: symbol);
    final tier = fvText(row['tier'], missing: 'C');
    final held = row['held'] == true;
    final offUniverse = row['in_market'] == false;
    final locked = row['sync_locked'] == true;
    final pending = fvInt(row['pending_note_count']);
    final priceStatus = fvText(row['price_status'], missing: 'missing');
    final fresh = priceStatus == 'available' && row['quote_state'] == 'intraday';
    final stale = priceStatus == 'stale';
    final hasChange =
        (priceStatus == 'available' || priceStatus == 'persisted' || stale) &&
            row['change'] != null &&
            row['change_percent'] != null;
    final changeVal = fvNumber(row['change']);
    final changeSign = (changeVal != null && changeVal > 0) ? '+' : '';
    final changeText = hasChange
        ? '$changeSign${legacy.accountingNumber(row['change'], decimals: 2)}'
        : '待行情';
    final pctText = hasChange ? fvSignedPercent(row['change_percent']) : '—';
    final dateText = fresh
        ? '盤中'
        : row['price_date'] != null
            ? fmtIsoMonthDay(fvText(row['price_date'], missing: ''))
            : '缺值';
    final targetText = row['target_price'] == null
        ? '—'
        : legacy.accountingNumber(row['target_price'], decimals: 2);
    final statusNote = pending > 0
        ? '待追蹤 $pending'
        : held
            ? '已持有'
            : row['target_price'] == null
                ? '未設定'
                : '觀察中';
    final stockSubtitle = '$symbol · $tier池';

    Widget cellText(
      String text, {
      required Color color,
      required double fontSize,
      FontWeight weight = FontWeight.w700,
      Alignment alignment = Alignment.centerRight,
      Key? key,
    }) =>
        Align(
          alignment: alignment,
          child: FittedBox(
            fit: BoxFit.scaleDown,
            alignment: alignment,
            child: Text(
              text,
              key: key,
              maxLines: 1,
              softWrap: false,
              style: TextStyle(color: color, fontSize: fontSize, fontWeight: weight),
            ),
          ),
        );

    return Card(
      key: ValueKey('watch-row-$symbol'),
      margin: const EdgeInsets.only(bottom: 6),
      elevation: 0,
      color: Colors.white,
      clipBehavior: Clip.antiAlias,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12),
        side: BorderSide(
          color: offUniverse ? const Color(0xFFF0C987) : fvCleanCardBorder,
        ),
      ),
      child: InkWell(
        borderRadius: BorderRadius.circular(12),
        onTap: () => widget.onOpenStock?.call(symbol),
        child: Padding(
          padding: EdgeInsets.fromLTRB(9, 10, managing ? 4 : 9, 10),
          child: Row(
            children: [
              Expanded(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Row(
                      key: Key('watch-primary-row-$symbol'),
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        _gridCell(
                          Row(
                            children: [
                              Expanded(
                                child: Text(
                                  name,
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: const TextStyle(
                                    color: fvInk,
                                    fontSize: 16.5,
                                    fontWeight: FontWeight.w800,
                                  ),
                                ),
                              ),
                              if (stale)
                                const Tooltip(
                                  message: '非即時參考報價',
                                  child: Icon(Icons.schedule, color: fvMuted, size: 13),
                                ),
                              if (offUniverse)
                                const Tooltip(
                                  message: '已退出有效名冊 · 仍保留關注',
                                  child: Icon(
                                    Icons.warning_amber_rounded,
                                    color: Color(0xFFB7791F),
                                    size: 14,
                                  ),
                                ),
                              if (locked)
                                const Tooltip(
                                  message: '已鎖定觀察池',
                                  child: Icon(Icons.lock_outline, color: fvMuted, size: 13),
                                ),
                            ],
                          ),
                          28,
                          first: true,
                        ),
                        _gridCell(
                          Align(
                            alignment: Alignment.centerRight,
                            child: FittedBox(
                              fit: BoxFit.scaleDown,
                              alignment: Alignment.centerRight,
                              child: fvLimitPriceText(
                                row,
                                legacy.accountingNumber(
                                  row['market_price'],
                                  decimals: 2,
                                  missing: '—',
                                ),
                                fontSize: 18.5,
                                ordinaryColor:
                                    hasChange ? fvSignedColor(row['change']) : fvInk,
                              ),
                            ),
                          ),
                          24,
                        ),
                        _gridCell(
                          cellText(
                            pctText,
                            color: hasChange ? fvSignedColor(row['change']) : fvMuted,
                            fontSize: 17,
                            weight: FontWeight.w800,
                          ),
                          26,
                        ),
                        _gridCell(
                          cellText(
                            targetText,
                            color: row['target_price'] == null ? fvMuted : fvInk,
                            fontSize: 16,
                            weight: FontWeight.w700,
                          ),
                          22,
                          last: true,
                        ),
                      ],
                    ),
                    const SizedBox(height: 3),
                    Row(
                      key: Key('watch-secondary-row-$symbol'),
                      crossAxisAlignment: CrossAxisAlignment.end,
                      children: [
                        _gridCell(
                          cellText(
                            stockSubtitle,
                            color: fvMuted,
                            fontSize: 11.5,
                            weight: FontWeight.w500,
                            alignment: Alignment.centerLeft,
                          ),
                          28,
                          first: true,
                        ),
                        _gridCell(
                          cellText(
                            dateText,
                            color: fresh ? fvTeal : fvMuted,
                            fontSize: 11.5,
                            weight: fresh ? FontWeight.w700 : FontWeight.w500,
                          ),
                          24,
                        ),
                        _gridCell(
                          cellText(
                            changeText,
                            key: Key('watch-price-change-$symbol'),
                            color: hasChange ? fvSignedColor(row['change']) : fvMuted,
                            fontSize: 12,
                            weight: FontWeight.w600,
                          ),
                          26,
                        ),
                        _gridCell(
                          cellText(
                            statusNote,
                            color: pending > 0 ? const Color(0xFF9A5A10) : fvMuted,
                            fontSize: 11.5,
                            weight: pending > 0 ? FontWeight.w700 : FontWeight.w500,
                          ),
                          22,
                          last: true,
                        ),
                      ],
                    ),
                    if (offUniverse) ...[
                      const SizedBox(height: 4),
                      const Text(
                        '已退出有效名冊 · 仍保留關注',
                        style: TextStyle(
                          color: Color(0xFF9A5A10),
                          fontSize: 11,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  ],
                ),
              ),
              if (managing) ...[
                IconButton(
                  tooltip: '調整觀察池與鎖定',
                  visualDensity: VisualDensity.compact,
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(minWidth: 34, minHeight: 34),
                  onPressed: () => editPool(row),
                  icon: Icon(
                    locked ? Icons.lock : Icons.tune,
                    size: 18,
                    color: fvTeal,
                  ),
                ),
                IconButton(
                  tooltip: '移除關注',
                  visualDensity: VisualDensity.compact,
                  padding: EdgeInsets.zero,
                  constraints: const BoxConstraints(minWidth: 34, minHeight: 34),
                  onPressed: () => removeSymbol(symbol),
                  icon: const Icon(Icons.close, size: 18, color: fvMuted),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) => Material(
        color: fvCleanBg,
        child: SafeArea(
          bottom: false,
          child: FutureBuilder<dynamic>(
            future: data,
            builder: (context, snapshot) {
              final allRows = List<dynamic>.from(fvRows(snapshot.data ?? lastGoodData));
              allRows.sort((a, b) {
                final x = '${fvMap(a)['tier'] ?? 'C'}'
                    .compareTo('${fvMap(b)['tier'] ?? 'C'}');
                return x != 0
                    ? x
                    : fvInt(fvMap(a)['sort_order'])
                        .compareTo(fvInt(fvMap(b)['sort_order']));
              });
              final manualRows = allRows
                  .where((r) => fvMap(r)['auto_held'] != true)
                  .toList();
              final followups = allRows.fold<int>(
                0,
                (total, row) => total + fvInt(fvMap(row)['pending_note_count']),
              );
              final filtered = _applyFilter(allRows);
              final visibleRows = managing
                  ? filtered.where((r) => fvMap(r)['auto_held'] != true).toList()
                  : filtered;
              final canReorder = managing && poolFilter == 'ALL';

              if (snapshot.connectionState != ConnectionState.done &&
                  lastGoodData == null) {
                return ListView(
                  padding: const EdgeInsets.fromLTRB(14, 10, 14, 28),
                  children: [
                    _topToolbar(null),
                    const SizedBox(height: 12),
                    fvBoundedState('關注清單載入中'),
                  ],
                );
              }
              if (snapshot.hasError && lastGoodData == null) {
                return ListView(
                  padding: const EdgeInsets.fromLTRB(14, 10, 14, 28),
                  children: [
                    _topToolbar(null),
                    const SizedBox(height: 12),
                    fvPanel(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Row(
                            children: [
                              const Expanded(child: Text('關注清單暫時無法使用')),
                              TextButton(onPressed: reload, child: const Text('重試')),
                            ],
                          ),
                          const Text(
                            '若持續失敗，請重新開啟 App 登入',
                            style: TextStyle(color: fvMuted, fontSize: 12),
                          ),
                        ],
                      ),
                    ),
                  ],
                );
              }
              if (allRows.isEmpty) {
                return ListView(
                  padding: const EdgeInsets.fromLTRB(14, 10, 14, 28),
                  children: [
                    _topToolbar(0),
                    const SizedBox(height: 12),
                    fvPanel(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          const Text('目前沒有關注股票', style: TextStyle(color: fvMuted)),
                          const SizedBox(height: 10),
                          FilledButton.icon(
                            onPressed: add,
                            icon: const Icon(Icons.search),
                            label: const Text('搜尋股票代號或中文名稱'),
                            style: FilledButton.styleFrom(backgroundColor: fvTeal),
                          ),
                        ],
                      ),
                    ),
                  ],
                );
              }

              final headerWidget = Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  _topToolbar(manualRows.length, followups: followups),
                  const SizedBox(height: 8),
                  if (snapshot.connectionState != ConnectionState.done)
                    fvBoundedState('清單更新中，保留上次有效資料', icon: Icons.sync),
                  if (snapshot.hasError)
                    fvPanel(
                      child: Row(
                        children: [
                          const Expanded(child: Text('更新失敗，顯示上次有效資料')),
                          TextButton(onPressed: reload, child: const Text('重試')),
                        ],
                      ),
                    ),
                  if (visibleRows.isEmpty)
                    fvBoundedState('此分類目前沒有關注股票')
                  else if (managing || !cardWallMode)
                    _tableHeader(),
                ],
              );

              if (canReorder) {
                return RefreshIndicator(
                  onRefresh: () async {
                    reload();
                    await data;
                  },
                  child: ReorderableListView.builder(
                    key: const Key('final-watchlist-scroll'),
                    padding: const EdgeInsets.fromLTRB(14, 10, 14, 28),
                    header: headerWidget,
                    footer: const SizedBox(height: 12),
                    itemCount: visibleRows.length,
                    buildDefaultDragHandles: false,
                    onReorder: (oldIndex, newIndex) =>
                        reorder(manualRows, oldIndex, newIndex),
                    itemBuilder: (context, index) {
                      final row = fvMap(visibleRows[index]);
                      final symbol = fvText(row['symbol']);
                      return ReorderableDelayedDragStartListener(
                        key: ValueKey('watch-$symbol'),
                        index: index,
                        child: _watchRowCard(row),
                      );
                    },
                  ),
                );
              }

              if (!managing && cardWallMode && visibleRows.isNotEmpty) {
                return RefreshIndicator(
                  onRefresh: () async {
                    reload();
                    await data;
                  },
                  child: ListView(
                    key: const Key('final-watchlist-scroll'),
                    padding: const EdgeInsets.fromLTRB(14, 10, 14, 28),
                    children: [
                      headerWidget,
                      const SizedBox(height: 4),
                      _watchCardWall(visibleRows),
                    ],
                  ),
                );
              }

              return RefreshIndicator(
                onRefresh: () async {
                  reload();
                  await data;
                },
                child: ListView.builder(
                  key: const Key('final-watchlist-scroll'),
                  padding: const EdgeInsets.fromLTRB(14, 10, 14, 28),
                  itemCount: visibleRows.length + 1,
                  itemBuilder: (context, index) {
                    if (index == 0) return headerWidget;
                    final row = fvMap(visibleRows[index - 1]);
                    return _watchRowCard(row);
                  },
                ),
              );
            },
          ),
        ),
      );
}
