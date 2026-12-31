// Every hover explanation in the app, in one place for review.
//
// House rules: one or two short plain sentences for a reader without a finance
// background. Controls say what happens when pressed. Definitions must match
// services/market-data/app/{signals,metrics,evidence,backtest,simulation}.py.
// A signal is a rule's reading of past prices: never word it as advice or as a
// likely profit.

const SEVEN_DAY = "How much the price changed over the last 7 days, in percent.";
const NOT_ADVICE = "This is a fixed rule, not advice or a forecast.";

export const TIPS = {
  // Navigation
  "nav.overview": "Shows your holdings, today's brief and every asset.",
  "nav.watchlist": "Lists assets sold on Pluang, with prices you can search and star.",
  "nav.trackRecord": "Shows what happened to prices after past BUY, SELL and WAIT signals.",
  "nav.assets": "Lists every asset with its price and signal.",
  "nav.ask": "Opens a chat about your assets. It can explain a signal but cannot change it.",
  "nav.alerts": "Sets up browser notifications for your holdings, signal changes and sudden moves.",
  "nav.signIn": "Sign in or create an account to use your holdings on other devices.",
  "nav.account": "Shows which account you are using and lets you sign out.",
  "nav.backOverview": "Returns to the overview.",
  "nav.back": "Returns to the tab you came from.",
  "nav.updated": "When the latest brief was written, in Jakarta time. Prices and signals refresh separately, every 5 minutes while this page is open.",
  retry: "Tries to load the data again.",

  // Signals
  "signal.BUY": `The price looks low against its own last 30 days, and no safety check is holding the signal back. ${NOT_ADVICE}`,
  "signal.SELL": `The price looks high against its own last 30 days. ${NOT_ADVICE}`,
  "signal.WAIT": "The price is not clearly low or high, there is too little history, or a safety check held back a BUY.",
  "signal.none": "There is no recent price history for this asset, or the rule does not suit it, so there is no signal.",
  "signal.column": `Compares the price with its own recent history and answers BUY, SELL or WAIT. ${NOT_ADVICE}`,
  "signal.watch": "Assets whose signal is BUY or SELL right now. If there are none, every asset is listed.",

  // Asset table
  "col.price": "The latest price in rupiah. Where buying and selling prices differ, this is usually the one you pay to buy.",
  "col.change7d": SEVEN_DAY,
  "col.sparkline": "The price over the last 30 days. Each line is scaled to its own low and high, so compare shapes, not heights.",
  "col.updated": "When the last price was recorded, in Jakarta time. Some Pluang assets show the date of the last trading day instead.",
  "filter.all": "Shows every asset, including the ones listed on Pluang.",
  "filter.group": "Shows only the assets in this group.",
  "filter.pluang": "Shows only assets listed on Pluang. The same rule gives a signal to those with enough price history.",
  "assets.unpriced": "These assets have no recent price, so they are kept out of the way. Press to show or hide them.",
  "assets.open": "Opens this asset's chart, the reasons for its signal and a what-if calculator.",

  // Holdings
  "holdings.add": "Opens a form for what you own and what you paid. It is saved in this browser, or in your account if you are signed in.",
  "holdings.edit": "Opens your list so you can add, change or remove purchases.",
  "holdings.change7d": "How much the value of what you hold now changed in 7 days, from price moves alone.",
  "holdings.pl": "Profit or loss so far: today's value minus what you paid. It uses the price you pay to buy, so selling now may give you less.",
  "holdings.avgCost": "What you paid per unit on average, in rupiah. Profit and loss are measured from this price.",
  "holdings.addRow": "Adds a row. List the same asset twice if you bought it at different prices.",
  "holdings.removeRow": "Takes this purchase off the list. Nothing changes until you press Save.",
  "holdings.import": "Copies the holdings kept in this browser into the list. Press Save to keep them in your account.",
  "holdings.save": "Replaces your saved holdings with this list.",
  "holdings.cancel": "Closes this window without saving your changes.",

  // Brief
  "brief.title": "A short AI-written summary for each group of assets. It explains the signals but does not decide them.",
  "brief.changes": "What changed between the two latest saved runs: signals, percentiles of assets you hold, and 7-day moves.",
  "brief.toggle": "Shows or hides the other summaries and what changed since the last run.",
  "brief.followUp": "Opens the chat so you can type your own question.",

  // Ask
  "ask.about": "Opens the chat and sends a question about this asset right away.",
  "ask.chip": "Sends this question right away, along with your holdings if you added any.",
  "ask.send": "Sends your question, along with your holdings if you added any, so the answer can refer to them.",
  "ask.close": "Closes the chat. Your messages stay here until you reload the page.",

  // Asset detail: chart
  "chart.range": "Changes how many days the chart shows. The signal and the figures below stay the same.",
  "chart.average": "The dashed line is the average price over the last 30 days. The rule checks how far today's price is from it.",

  // Asset detail: statistics
  "stat.range": "The lowest and highest daily price in the last 30 days.",
  "stat.percentile": "Where the price sits between its 30-day low (0) and 30-day high (100). The rule reads 25 or less as low and 75 or more as high.",
  "stat.vsAverage": "How far the price is from its 30-day average. The rule reads 3% below as low and 3% above as high (1% for USD).",
  "stat.rsi": "Compares the size of daily gains and losses over 14 days, from 0 to 100. The rule reads under 30 as low and over 70 as high.",
  "stat.momentum": "Rising or falling means RSI moved at least 5 points in 7 days. While it is falling, the rule holds back a BUY.",
  "stat.trend": "Up means the price is above a rising 50-day average (SMA), down means below a falling one. It is context, not one of the rule's three checks.",
  "stat.longTrend": "Up means the price is above a rising 200-day average (SMA), down means below a falling one. Down holds back a BUY.",
  "stat.macd": "Compares a fast and a slow average to show whether a price move is gaining or losing pace. It does not affect the signal.",
  "stat.volatility": "The average size of a daily price move over 14 days, up or down (similar to ATR). A higher number means a bumpier price.",

  // Asset detail: cards
  "why.title": "The reasons behind the current signal. The rule decides the signal; any written summary only explains it.",
  "why.backtest": "The same rule replayed on past prices. Its limits were chosen on this same history, so it is context, not a forecast.",
  "why.trackRecord": "Opens the full past results for this asset.",
  "goldVsRupiah.title": "Splits gold's price move in rupiah into two parts: gold's own move in dollars, and the rupiah's move against the dollar.",
  "votes.title": "Which models gave a signal for this asset. Only the fixed rule is running; no machine-learning model takes part.",

  // Simulator
  "sim.title": "Shows how a purchase or a holding would have done over past periods, plus a range of simulated outcomes. It is not a forecast.",
  "sim.horizon": "Sets how many days you hold before selling.",
  "sim.buy": "Assumes you pay today's sell price and later receive the buyback price, so the gap between them counts against you.",
  "sim.hold": "Assumes you already own it and compares today's buyback price with a later one. What you first paid is not used.",
  "sim.byRupiah": "Lets you type the amount in rupiah.",
  "sim.byQuantity": "Lets you type the amount as a quantity instead of rupiah.",
  "sim.quick": "Fills in this amount. “jt” is short for juta, one million rupiah.",
  "sim.mine": "Fills in the quantity you hold and switches to “I already hold”.",
  "sim.sellPrice": "The price you pay when you buy.",
  "sim.buyback": "The price you receive when you sell. It is normally lower than the price you pay.",
  "sim.spread": "The gap between the price you pay and the buyback price you receive. The price must rise by more than this gap before a purchase breaks even.",
  "sim.history": "Takes each day of the last 180 as a starting point, holds for the chosen period, and records the result. One such period is a window.",
  "sim.median": "The middle result: half of the outcomes were better and half were worse.",
  "sim.histogram": "Taller bars mean more past periods ended with that result. The dashed line marks zero and the solid line marks the median.",
  "sim.endedUp": "The share of past periods that ended above zero.",
  "sim.middleRange": "The middle 80% of past results fell in this range. One in ten was lower and one in ten was higher.",
  "sim.projection": "Imaginary futures made by drawing at random from this asset's own past daily moves. It shows a spread of outcomes, not a forecast.",
  "sim.pathsUp": "The share of simulated futures that ended above zero.",
  "sim.fan": "The line is the middle simulated path and the band holds the middle 80%. Both start from today's buyback price.",
  "sim.projectionRange": "The middle 80% of simulated results fell in this range. One in ten was lower and one in ten was higher.",

  // Track record
  "track.bps": "A basis point (bps) is one hundredth of a percent, so 100 bps is 1%.",
  "track.anyDay": "What happened 30 days after every day in this period, whatever the signal was. Each signal is compared with this.",
  "track.label": "The signal the rule would have given on a past day, using only prices known by then.",
  "track.days": "How many past days had this signal. Nearby days share most of the same 30-day period, so they are not separate proof.",
  "track.episodes": "How many separate runs of this signal there were. Ten BUY days in a row count as one episode.",
  "track.upRate": "The share of these days that led to a gain 30 days later, after trading costs. Compare it with the figure for any day.",
  "track.median": "The middle 30-day result: half of these days did better and half did worse. A few extreme results barely move it.",
  "track.mean": "The average 30-day result. A few very large gains or losses can pull it up or down.",
  "track.ci": "A likely range for the true mean, given limited history. If the any-day mean is inside it, this signal cannot be told apart from an ordinary day.",
  "track.edge": "This signal's mean result minus the mean for any day. Below zero means it did worse than an ordinary day in the past.",
  "track.edgeBar": "The edge drawn as a bar: right of the centre line is better than any day, left is worse. Each asset has its own scale.",
  "track.thin": "Fewer than 20 past days had this signal, so treat these figures as a hint.",
  "track.live": "Real signals saved day by day since recording began. Each is scored only with prices that came after it.",
  "track.closedDays": "Saved days whose 30-day wait is over, so the result is known. Results are shown once there are 20.",

  // Watchlist
  "watch.search": "Narrows the list by name or ticker as you type.",
  "watch.category": "Shows only one type of asset.",
  "watch.favoritesOnly": "Shows only the assets you starred.",
  "watch.star": "Adds this asset to your favorites in this browser. Press again to remove it.",
  "watch.intraday": "Shows price samples from the last 2 hours.",
  "watch.daily": "Shows one price per day for the last 90 days.",
  "watch.values": "Shows or hides the exact numbers behind the chart.",
  "watch.pluang": "Opens this asset's page on Pluang in a new tab.",
  "price.close": "The last price of the trading day.",
  "price.nav": "Net asset value: what one unit of the fund is worth, worked out once per trading day.",
  "price.indicative": "A reference price. The price you actually get when trading may differ.",
  "price.midpoint": "Halfway between the buying price and the selling price.",
  "price.purchase-close": "The last price of the day for buying this gold.",

  // Alerts dialog
  "alerts.takeProfit": "Notifies you when a holding is this far above what you paid. It never sells anything for you.",
  "alerts.stopLoss": "Notifies you when a holding is this far below what you paid. It never sells anything for you.",
  "alerts.turnOn": "Asks your browser for permission, then sends your holdings to the server so it can check them.",
  "alerts.turnOff": "Stops all alerts in this browser and deletes the holdings kept for them on the server.",
  "alerts.test": "Sends one sample notification to this browser.",
  "alerts.save": "Saves these settings and keeps alerts on.",
  "alerts.cancel": "Closes this window without turning alerts on.",

  // Account dialog
  "account.switch": "Switches this form between signing in and creating an account.",
  "account.signOut": "Signs you out in this browser. Holdings saved in your account stay there.",
} as const;

export type TipId = keyof typeof TIPS;

/** Spread onto any element to give it an explanation: `<button {...tip("ask.send")}>`. */
export const tip = (id: TipId) => ({ "data-tip": id });
