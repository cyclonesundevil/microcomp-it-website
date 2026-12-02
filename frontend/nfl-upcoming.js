document.addEventListener('DOMContentLoaded', () => {
    const apiBase = ['5178', '5179', '5180'].includes(window.location.port) ? 'http://127.0.0.1:5010' : '';
    const progressPanel = document.getElementById('upcoming-progress');
    const progressValue = document.getElementById('upcoming-progress-value');
    const progressElapsed = document.getElementById('upcoming-progress-elapsed');
    const progressFill = document.getElementById('upcoming-progress-fill');
    const message = document.getElementById('upcoming-message');
    const cacheStatus = document.getElementById('upcoming-cache-status');
    const tableBody = document.getElementById('upcoming-table-body');
    const upcomingBoardWrap = tableBody?.closest('.nfl-table-wrap');
    const rosterBasisMessage = document.getElementById('roster-basis-message');
    const rosterBasisButtons = Array.from(document.querySelectorAll('[data-roster-basis]'));
    const rosterComparisonPanel = document.getElementById('roster-comparison-panel');
    const rosterComparisonBody = document.getElementById('roster-comparison-body');
    const signalsGrid = document.getElementById('model-signals-grid');
    const performanceMessage = document.getElementById('weekly-performance-message');
    const performanceBody = document.getElementById('weekly-performance-body');
    const performanceWeekSelect = document.getElementById('weekly-performance-week');
    const residualStatus = document.getElementById('market-residual-status');
    const residualResults = document.getElementById('market-residual-results');
    const residualPerformance = document.getElementById('market-residual-performance');
    const trialStatus = document.getElementById('pick-trial-status');
    const trialResults = document.getElementById('pick-trial-results');
    const trialPerformance = document.getElementById('pick-trial-performance');
    const refreshButton = document.getElementById('load-upcoming');
    let pollTimer = null;
    let elapsedTimer = null;
    let startedAt = null;
    let displayedSeason = null;
    let upcomingRequestId = 0;
    let lastProgressPercent = 0;
    const initialParams = new URLSearchParams(window.location.search);
    const initialRosterBasis = initialParams.get('roster_basis');
    let selectedRosterBasis = ['static', 'active', 'comparison'].includes(initialRosterBasis) ? initialRosterBasis : 'active';
    let rosterBasisExplicit = ['static', 'active', 'comparison'].includes(initialRosterBasis);

    const teamCodeAliases = {
        ARZ: 'ARI',
        JAC: 'JAX',
        LAR: 'LA',
        STL: 'LA',
        WSH: 'WAS',
    };

    function canonicalTeamCode(team) {
        const code = String(team || '').trim().toUpperCase();
        return teamCodeAliases[code] || code;
    }

    function updateElapsed() {
        if (!startedAt || !progressElapsed) return;
        progressElapsed.textContent = `Elapsed ${Math.floor((Date.now() - startedAt) / 1000)}s`;
    }

    function showProgress(percent, statusMessage, options = {}) {
        if (!startedAt) {
            startedAt = Date.now();
            elapsedTimer = window.setInterval(updateElapsed, 1000);
        }
        const nextPercent = Math.max(0, Math.min(100, Number(percent) || 0));
        const safePercent = options.allowBackward ? nextPercent : Math.max(lastProgressPercent, nextPercent);
        if (!options.allowBackward && nextPercent <= lastProgressPercent && progressPanel.hidden === false) {
            if (statusMessage) message.textContent = statusMessage;
            return;
        }
        lastProgressPercent = safePercent;
        progressPanel.hidden = false;
        progressValue.textContent = `${safePercent}%`;
        progressFill.style.width = `${safePercent}%`;
        if (statusMessage) message.textContent = statusMessage;
    }

    function stopTimers() {
        if (pollTimer) window.clearTimeout(pollTimer);
        if (elapsedTimer) window.clearInterval(elapsedTimer);
        pollTimer = null;
        elapsedTimer = null;
    }

    function resetProgress() {
        stopTimers();
        startedAt = null;
        lastProgressPercent = 0;
        progressElapsed.textContent = 'Elapsed 0s';
        progressValue.textContent = '0%';
        progressFill.style.width = '0%';
    }

    function showForecastFailure(statusMessage) {
        stopTimers();
        progressPanel.hidden = true;
        message.textContent = statusMessage || 'Forecast refresh failed. Please refresh to restart the rebuild.';
        cacheStatus.textContent = 'Forecast cache status: rebuild failed or stalled.';
        tableBody.innerHTML = '<tr><td colspan="12">Forecast refresh failed. Refresh the page to restart the rebuild.</td></tr>';
        if (rosterComparisonBody) rosterComparisonBody.innerHTML = '<tr><td colspan="13">Forecast refresh failed. Refresh the page to restart the rebuild.</td></tr>';
        renderModelSignals([]);
    }

    async function fetchJsonWithTimeout(url, options = {}, timeoutMs = 15000) {
        const controller = new AbortController();
        const timeout = window.setTimeout(() => controller.abort(), timeoutMs);
        try {
            const response = await fetch(url, { ...options, signal: controller.signal });
            const text = await response.text();
            let data;
            try {
                data = text ? JSON.parse(text) : {};
            } catch (error) {
                const preview = text.replace(/\s+/g, ' ').slice(0, 80);
                throw new Error(`Expected JSON but received ${response.status} ${response.statusText || 'response'}: ${preview || 'empty response'}`);
            }
            return { response, data };
        } finally {
            window.clearTimeout(timeout);
        }
    }

    async function fetchUpcomingStatus() {
        const { response, data } = await fetchJsonWithTimeout(`${apiBase}/api/v1/nfl/upcoming/status`, {}, 5000);
        if (!response.ok || !data.success) throw new Error(data.error || 'Unable to load forecast progress');
        return data.progress || {};
    }

    function marketFavoriteSpreadCell(homeMargin, marketHomeMargin, homeTeam, awayTeam, totalValue) {
        const total = totalValue === null || totalValue === undefined
            ? '--'
            : Number(totalValue).toFixed(1);
        if (homeMargin === null || homeMargin === undefined || marketHomeMargin === null || marketHomeMargin === undefined) {
            return total === '--' ? '--' : `-- / ${total}`;
        }
        const margin = Number(homeMargin);
        const marketMargin = Number(marketHomeMargin);
        if (Math.abs(marketMargin) < 1e-9) {
            return `PK / ${total}`;
        }
        const marketFavorite = marketMargin > 0 ? homeTeam : awayTeam;
        const marketFavoriteSpread = marketMargin > 0 ? -margin : margin;
        const signedSpread = marketFavoriteSpread > 0
            ? `+${marketFavoriteSpread.toFixed(1)}`
            : marketFavoriteSpread.toFixed(1);
        return `${marketFavorite} ${signedSpread} / ${total}`;
    }

    function formatDateTime(value) {
        if (!value) return '--';
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return value;
        return date.toLocaleString(undefined, {
            month: 'short',
            day: 'numeric',
            year: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
            timeZoneName: 'short',
        });
    }

    function formatCacheAge(seconds) {
        const age = Number(seconds);
        if (!Number.isFinite(age) || age < 0) return '';
        if (age < 60) return `${Math.round(age)}s old`;
        if (age < 3600) return `${Math.round(age / 60)}m old`;
        if (age < 86400) return `${Math.round(age / 3600)}h old`;
        return `${Math.round(age / 86400)}d old`;
    }

    function formatPercent(value) {
        return value === null || value === undefined ? '--' : `${(Number(value) * 100).toFixed(1)}%`;
    }

    function formatNumber(value) {
        return value === null || value === undefined ? '--' : Number(value).toFixed(2);
    }

    function formatOneDecimal(value) {
        return value === null || value === undefined ? '--' : Number(value).toFixed(1);
    }

    function formatDelta(value) {
        if (value === null || value === undefined) return '--';
        const number = Number(value);
        if (!Number.isFinite(number)) return '--';
        if (Math.abs(number) < 0.05) return '0.0';
        return number > 0 ? `+${number.toFixed(1)}` : number.toFixed(1);
    }

    function formatPick(value) {
        return value ? String(value).toUpperCase() : '--';
    }

    function formatHomeMargin(value, schedule) {
        if (value === null || value === undefined) return '--';
        const number = Number(value);
        if (!Number.isFinite(number)) return '--';
        const team = schedule?.home_team || 'HOME';
        return `${team} ${number > 0 ? '+' : ''}${number.toFixed(1)}`;
    }

    function recordString(wins, losses, pushes, bets) {
        if (!bets) return 'No picks';
        const pushPart = pushes ? `-${pushes}` : '';
        return `${wins}-${losses}${pushPart}`;
    }

    function algorithmLink(model, season) {
        const href = `nfl-algorithm-performance.html?model=${encodeURIComponent(model)}&season=${encodeURIComponent(season)}`;
        return `<a href="${href}">${model}</a>`;
    }

    function escapeHtml(value) {
        return String(value ?? '').replace(/[&<>"']/g, (char) => ({
            '&': '&amp;',
            '<': '&lt;',
            '>': '&gt;',
            '"': '&quot;',
            "'": '&#39;',
        }[char]));
    }

    function signalClass(label) {
        const text = String(label || '').toLowerCase();
        if (text.includes('market-tracking') || text.includes('align') || text.includes('strong')) return 'signal-muted';
        if (text.includes('opportunity') || text.includes('divergence') || text.includes('explore') || text.includes('split') || text.includes('underdog')) return 'signal-opportunity';
        if (text.includes('moderate') || text.includes('mixed')) return 'signal-neutral';
        if (text.includes('high')) return 'signal-watch';
        return 'signal-muted';
    }

    function opportunityClass(tier) {
        const text = String(tier || '').toLowerCase();
        if (text === 'high') return 'signal-opportunity-high';
        if (text === 'moderate') return 'signal-opportunity';
        return 'signal-muted';
    }

    function formatRange(value) {
        return value === null || value === undefined ? '--' : Number(value).toFixed(1);
    }

    function renderStatusPills(statuses) {
        const entries = Object.entries(statuses || {}).filter(([model]) => model !== 'market');
        if (!entries.length) return '';
        return `<div class="model-status-pills">${entries.map(([model, status]) => `<span class="model-status-pill">${escapeHtml(model)}: ${escapeHtml(status)}</span>`).join('')}</div>`;
    }

    function setRosterBasisButtons() {
        rosterBasisButtons.forEach((button) => {
            const active = button.dataset.rosterBasis === selectedRosterBasis;
            button.classList.toggle('is-active', active);
            button.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
    }

    function updateRosterBasisUrl() {
        const url = new URL(window.location.href);
        url.searchParams.set('roster_basis', selectedRosterBasis);
        window.history.replaceState({}, '', url);
    }

    function rosterBasisNote(data) {
        const count = Number(data.availability_adjustment_count || 0);
        if (data.roster_basis === 'static') {
            return 'Showing pregame static roster projections. Approved roster adjustments are not applied.';
        }
        if (data.roster_basis === 'comparison') {
            return count
                ? `Comparing pregame static projections against known active roster projections with ${count} approved adjustment${count === 1 ? '' : 's'}.`
                : 'No approved roster adjustments are available for this week.';
        }
        return count
            ? `Showing projections with approved roster/inactive adjustments applied (${count} adjustment${count === 1 ? '' : 's'}).`
            : 'No approved roster adjustments are available for this week.';
    }

    function renderModelSignals(games) {
        if (!signalsGrid) return;
        const rows = (games || []).filter((game) => game && game.schedule && game.model_signals);
        if (!rows.length) {
            signalsGrid.innerHTML = '<article class="model-signal-card"><h3>No model signals available</h3><p>Signals appear when the cached upcoming forecast has model comparison metadata.</p></article>';
            return;
        }
        const sortedRows = rows.slice().sort((a, b) => {
            const aScore = Number(a?.model_signals?.opportunity_score || 0);
            const bScore = Number(b?.model_signals?.opportunity_score || 0);
            return bScore - aScore;
        });
        signalsGrid.innerHTML = sortedRows.map((game) => {
            const schedule = game.schedule;
            const signals = game.model_signals;
            const opportunity = escapeHtml(signals.opportunity_label || 'Market comparison');
            const agreement = escapeHtml(signals.agreement_label);
            const alignment = escapeHtml(signals.market_alignment_label);
            const total = escapeHtml(signals.total_outlook_label);
            return `
                <article class="model-signal-card">
                    <div class="model-signal-card-header">
                        <h3>${escapeHtml(schedule.away_team)} at ${escapeHtml(schedule.home_team)}</h3>
                        <span class="signal-badge ${opportunityClass(signals.opportunity_tier)}">${opportunity}</span>
                    </div>
                    <p class="model-signal-story">${escapeHtml(signals.story)}</p>
                    <div class="model-signal-badges">
                        <span class="signal-badge ${signalClass(signals.agreement_label)}">${agreement}</span>
                        <span class="signal-badge ${signalClass(signals.market_alignment_label)}">${alignment}</span>
                        <span class="signal-badge ${signalClass(signals.total_outlook_label)}">${total}</span>
                    </div>
                    <dl class="model-signal-metrics">
                        <div><dt>Spread gap</dt><dd>${formatRange(signals.max_spread_market_gap)}</dd></div>
                        <div><dt>Total gap</dt><dd>${formatRange(signals.max_total_market_gap)}</dd></div>
                        <div><dt>Spread range</dt><dd>${formatRange(signals.model_spread_range)}</dd></div>
                        <div><dt>Total range</dt><dd>${formatRange(signals.model_total_range)}</dd></div>
                        <div><dt>Favorite view</dt><dd>${Number(signals.models_favoring_market_favorite || 0)}</dd></div>
                        <div><dt>Opposite view</dt><dd>${Number(signals.models_favoring_market_underdog || 0)}</dd></div>
                        <div><dt>No output</dt><dd>${Number(signals.models_without_output || 0)}</dd></div>
                    </dl>
                    ${renderStatusPills(signals.model_statuses)}
                </article>
            `;
        }).join('');
    }

    function modelCell(prediction, schedule) {
        if (!prediction) return '--';
        if (prediction.status === 'unavailable') {
            return `Unavailable<br><small>${escapeHtml(prediction.unavailable_reason || '')}</small>`;
        }
        if (prediction.display_suppressed) {
            return 'Ineligible';
        }
        const cell = marketFavoriteSpreadCell(
            prediction.pred_margin,
            schedule.spread_line,
            prediction.home_team,
            prediction.away_team,
            prediction.pred_total,
        );
        return `${cell}${prediction.availability_adjusted ? ' *' : ''}${prediction.rsm_roster_overlay_applied ? ' [R]' : ''}`;
    }

    function marketCell(schedule) {
        return marketFavoriteSpreadCell(
            schedule.spread_line,
            schedule.spread_line,
            schedule.home_team,
            schedule.away_team,
            schedule.total_line,
        );
    }

    function adjustmentSummary(adjustments) {
        const rows = adjustments || [];
        if (!rows.length) return '--';
        return rows.map((item) => {
            const deltas = [
                item.margin_delta ? `spread ${formatDelta(item.margin_delta)}` : '',
                item.total_delta ? `total ${formatDelta(item.total_delta)}` : '',
            ].filter(Boolean).join(', ');
            const source = item.source ? ` (${escapeHtml(item.source)})` : '';
            return `${escapeHtml(item.team || '')}: ${escapeHtml(item.label || 'Availability adjustment')}${deltas ? `; ${deltas}` : ''}${source}`;
        }).join('<br>');
    }

    function rosterFreshnessText(context) {
        if (!context) return 'roster intelligence unavailable';
        const age = context.cache_age_seconds === null || context.cache_age_seconds === undefined
            ? 'unknown cache age'
            : formatCacheAge(context.cache_age_seconds);
        const generatedAt = context.generated_at ? formatDateTime(context.generated_at) : 'unknown scan time';
        return `Roster scan ${age || 'just refreshed'}; generated ${generatedAt}.`;
    }

    function rosterEventsForTeams(context, teams) {
        const allEvents = Array.isArray(context?.events) ? context.events : [];
        const selected = (teams || []).filter(Boolean);
        const selectedCanonical = new Set(selected.map(canonicalTeamCode));
        const eventsByTeam = new Map(selected.map((team) => [canonicalTeamCode(team), []]));
        allEvents.forEach((event) => {
            const code = canonicalTeamCode(event.team);
            if (!selectedCanonical.has(code)) return;
            if (!eventsByTeam.has(code)) eventsByTeam.set(code, []);
            eventsByTeam.get(code).push(event);
        });
        const balanced = [];
        selected.forEach((team) => {
            balanced.push(...(eventsByTeam.get(canonicalTeamCode(team)) || []).slice(0, 3));
        });
        return balanced.slice(0, 6);
    }

    function gameHasAppliedAvailabilityAdjustment(game) {
        return Object.values(game.models || {}).some((prediction) => prediction?.availability_adjusted || prediction?.rsm_roster_overlay_applied);
    }

    function upcomingRosterEventText(context, schedule) {
        const events = rosterEventsForTeams(context, [schedule.away_team, schedule.home_team]);
        if (!events.length) return '';
        return events.map((event) => {
            const source = event.source_type ? event.source_type.replaceAll('_', ' ') : 'source';
            const observedAt = event.observed_at ? `, observed ${formatDateTime(event.observed_at)}` : '';
            return `${escapeHtml(event.team || '')} ${escapeHtml(event.position || '')} ${escapeHtml(event.player || '')}: ${escapeHtml(event.event_type || 'ROSTER_EVENT')} (${escapeHtml(source)}, ${escapeHtml(event.confidence || 'medium')}${escapeHtml(observedAt)})`;
        }).join('<br>');
    }

    function upcomingRosterHover(context, game) {
        const schedule = game.schedule || {};
        const events = rosterEventsForTeams(context, [schedule.away_team, schedule.home_team]);
        const applied = gameHasAppliedAvailabilityAdjustment(game);
        const hasRsmOverlay = Object.values(game.models || {}).some((prediction) => prediction?.rsm_roster_overlay_applied);
        const status = hasRsmOverlay
            ? 'RSM/RSM+ cells include a roster-strength overlay from these alerts; non-RSM cells are unchanged.'
            : applied
                ? 'These cells include approved availability adjustments.'
            : events.length
                ? 'Detected roster alerts are shown here but are not applied to these algorithm cells.'
                : 'No high-impact roster alerts detected for this matchup.';
        const eventText = upcomingRosterEventText(context, schedule);
        return `
            <span class="upcoming-roster-hover" tabindex="0" aria-label="Roster changes for ${escapeHtml(schedule.away_team || '')} at ${escapeHtml(schedule.home_team || '')}">
                roster
                <span class="upcoming-roster-tooltip" role="tooltip">
                    <b>${escapeHtml(status)}</b>
                    <span>${eventText || 'No roster changes to show.'}</span>
                </span>
            </span>
        `;
    }

    function closeRosterTooltips(except = null) {
        document.querySelectorAll('.upcoming-roster-hover.is-open').forEach((chip) => {
            if (chip !== except) chip.classList.remove('is-open');
        });
    }

    function renderGames(data) {
        if (upcomingBoardWrap) upcomingBoardWrap.hidden = data.roster_basis === 'comparison';
        if (rosterComparisonPanel) rosterComparisonPanel.hidden = data.roster_basis !== 'comparison';
        const rosterContext = data.roster_context;
        const rosterEventCount = Array.isArray(rosterContext?.events) ? rosterContext.events.length : 0;
        if (rosterBasisMessage) {
            rosterBasisMessage.textContent = `${rosterBasisNote(data)} ${rosterFreshnessText(rosterContext)} ${rosterEventCount} high-impact roster alert${rosterEventCount === 1 ? '' : 's'} detected. Use each game's roster hover for details.`;
        }
        if (!data.games.length) {
            progressPanel.hidden = true;
            message.textContent = data.message || 'No upcoming games were found in the schedule feed.';
            tableBody.innerHTML = '<tr><td colspan="12">No upcoming games were found in the schedule feed.</td></tr>';
            renderModelSignals([]);
            return;
        }

        const invalid = data.games.some((game) => !game?.schedule?.away_team || !game?.schedule?.home_team);
        if (invalid) {
            message.textContent = 'The cached forecast is invalid and is being rebuilt.';
            tableBody.innerHTML = '<tr><td colspan="12">Forecast data is invalid. Refreshing the forecast...</td></tr>';
            renderModelSignals([]);
            return;
        }

        progressPanel.hidden = true;
        const ageLabel = formatCacheAge(data.cache_age_seconds);
        cacheStatus.textContent = data.generated_at
            ? `Forecast board last rebuilt ${formatDateTime(data.generated_at)}${ageLabel ? ` (${ageLabel})` : ''}.`
            : 'Forecast board rebuild timestamp unavailable.';
        message.textContent = data.cache_target_mismatch
            ? `${data.message} Each cell shows the market favorite's spread / total.`
            : `Season ${data.season}, week ${data.week}. Known Active includes approved availability adjustments when present; detected roster alerts are in each game's roster hover.`;
        tableBody.innerHTML = data.games.map((game) => {
            const schedule = game.schedule;
            const market = marketCell(schedule);
            const status = schedule.is_completed ? `<br><small>Final: ${schedule.away_team} ${schedule.away_score}, ${schedule.home_team} ${schedule.home_score}</small>` : '';
            return `<tr><td>${escapeHtml(schedule.away_team)} at ${escapeHtml(schedule.home_team)}<br><small>${escapeHtml(schedule.gameday || '--')} ${escapeHtml(schedule.gametime || '')}</small>${status}${upcomingRosterHover(rosterContext, game)}</td><td>${market}</td>${['baseline', 'enhanced', 'market_blend', 'market-residual-v1', 'mean_reversion', 'current_season_matrix', 'rothstein', 'rothstein_plus', 'rsm_stage7c', 'rsm_plus'].map((model) => `<td>${modelCell(game.models[model], schedule)}</td>`).join('')}</tr>`;
        }).join('');
        renderModelSignals(data.games);
    }

    function renderRosterComparison(data) {
        if (upcomingBoardWrap) upcomingBoardWrap.hidden = true;
        if (rosterComparisonPanel) rosterComparisonPanel.hidden = false;
        if (rosterBasisMessage) rosterBasisMessage.textContent = rosterBasisNote(data);
        progressPanel.hidden = true;
        const ageLabel = formatCacheAge(data.cache_age_seconds);
        cacheStatus.textContent = data.generated_at
            ? `Forecast board last rebuilt ${formatDateTime(data.generated_at)}${ageLabel ? ` (${ageLabel})` : ''}.`
            : 'Forecast board rebuild timestamp unavailable.';
        message.textContent = `Season ${data.season}, week ${data.week}. Comparing pregame static roster projections to known active roster projections.`;
        const rows = data.comparison_rows || [];
        if (!rows.length) {
            rosterComparisonBody.innerHTML = '<tr><td colspan="13">No roster comparison rows are available.</td></tr>';
            renderModelSignals(data.games || []);
            return;
        }
        rosterComparisonBody.innerHTML = rows.map((row) => {
            const schedule = row.schedule || {};
            const matchup = `${escapeHtml(row.matchup || '')}<br><small>${escapeHtml(schedule.gameday || '--')} ${escapeHtml(schedule.gametime || '')}</small>`;
            const atsClass = row.ats_pick_changed ? ' class="pick-changed"' : '';
            const ouClass = row.ou_pick_changed ? ' class="pick-changed"' : '';
            return `<tr>
                <td>${matchup}</td>
                <td>${escapeHtml(row.model === 'market-residual-v1' ? 'Market Residual' : row.model)}</td>
                <td>${formatHomeMargin(row.static_margin, schedule)}</td>
                <td>${formatHomeMargin(row.active_margin, schedule)}</td>
                <td>${formatDelta(row.margin_delta)}</td>
                <td>${formatOneDecimal(row.static_total)}</td>
                <td>${formatOneDecimal(row.active_total)}</td>
                <td>${formatDelta(row.total_delta)}</td>
                <td${atsClass}>${formatPick(row.static_ats_pick)}</td>
                <td${atsClass}>${formatPick(row.active_ats_pick)}</td>
                <td${ouClass}>${formatPick(row.static_ou_pick)}</td>
                <td${ouClass}>${formatPick(row.active_ou_pick)}</td>
                <td>${adjustmentSummary(row.adjustments)}</td>
            </tr>`;
        }).join('');
        renderModelSignals(data.games || []);
    }

    function shouldTrackBackgroundRefresh(data) {
        if (!data) return false;
        if (data.status === 'failed') return false;
        if (data.ready === false) return true;
        if (data.cache_target_mismatch) return true;
        if (data.refresh_scheduled && data.status === 'computing') return true;
        return false;
    }

    function showBackgroundRefreshProgress(data) {
        const progress = Math.max(10, Math.min(95, Number(data.progress) || 15));
        const target = data.requested_season && data.requested_week
            ? ` for season ${data.requested_season}, week ${data.requested_week}`
            : '';
        const stale = data.cache_target_mismatch
            ? ` Showing the last valid week ${data.week} board while the new forecast${target} is rebuilt.`
            : '';
        showProgress(progress, `${data.message || 'Forecast is being refreshed in the background.'}${stale}`);
    }

    function renderWeeklyPerformance(performance) {
        const rows = performance?.models || [];
        performanceMessage.textContent = `Season ${performance.season}, week ${performance.week}: ${performance.completed_games} completed game${performance.completed_games === 1 ? '' : 's'} graded so far.`;
        if (!rows.length) {
            performanceBody.innerHTML = '<tr><td colspan="8">No model performance is available yet.</td></tr>';
            return;
        }
        performanceBody.innerHTML = rows.map((row) => {
            const spreadRecord = recordString(row.spread_wins, row.spread_losses, row.spread_pushes, row.spread_bets);
            const totalRecord = recordString(row.total_wins, row.total_losses, row.total_pushes, row.total_bets);
            return `<tr><td>${algorithmLink(row.model, performance.season)}</td><td>${row.completed_games}</td><td>${spreadRecord}</td><td>${formatPercent(row.spread_win_rate)}</td><td>${totalRecord}</td><td>${formatPercent(row.total_win_rate)}</td><td>${formatNumber(row.margin_mae)}</td><td>${formatNumber(row.total_mae)}</td></tr>`;
        }).join('');
    }

    function populatePerformanceWeekSelector(season, displayedWeek) {
        displayedSeason = season;
        const maxWeek = Math.max(1, Number(displayedWeek) || 1);
        const previousSelection = Number(performanceWeekSelect.value);
        const selectedWeek = previousSelection >= 1 && previousSelection <= maxWeek ? previousSelection : maxWeek;
        performanceWeekSelect.innerHTML = Array.from({ length: maxWeek }, (_, index) => {
            const week = index + 1;
            return `<option value="${week}">Week ${week}</option>`;
        }).join('');
        performanceWeekSelect.value = String(selectedWeek);
    }

    async function loadPickTrial() {
        if (!trialStatus) return;
        const labels = { enhanced: 'Enhanced', rothstein_plus: 'Rothstein+', 'totals-price-calibration-v1': 'Totals Price Calibration' };
        try {
            const response = await fetch(`${apiBase}/api/v1/nfl/pick-trial/performance`);
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error('Pick trial is unavailable.');
            const rows = data.report.models;
            trialStatus.textContent = rows.some(row => row.status === 'approval_review')
                ? 'At least one trial has enough positive evidence for review before any board replacement.'
                : rows.some(row => row.status === 'inconclusive')
                    ? 'At least one trial reached the sample target with insufficient evidence of positive return.'
                    : 'Collecting pregame picks and final scores.';
            trialPerformance.innerHTML = rows.map(row => {
                const interval = row.return_ci95;
                const roi = formatPercent(row.return_per_unit);
                const uncertainty = interval ? `<br><small>95% interval ${formatPercent(interval[0])} to ${formatPercent(interval[1])}</small>` : '';
                return `<tr><th scope="row">${escapeHtml(labels[row.model] || row.model)}</th><td>${row.market === 'OU' ? 'O/U' : 'ATS'}</td><td>${row.priced_games}<br><small>${row.passes} passes · ${row.pending_picks} pending picks</small></td><td>${row.picks}<br><small>${row.wins}–${row.losses}–${row.pushes}</small></td><td>${formatPercent(row.win_rate)}</td><td>${roi}${uncertainty}</td></tr>`;
            }).join('');
            trialResults.hidden = false;
        } catch {
            trialResults.hidden = true;
            trialStatus.textContent = 'Pick trial is unavailable.';
        }
    }

    async function loadMarketResidualPerformance() {
        if (!residualStatus) return;
        try {
            const response = await fetch(`${apiBase}/api/v1/nfl/market-residual/performance`);
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error('Live comparison is unavailable.');
            const report = data.report;
            const count = `${report.matched_games} of ${report.minimum_review_games} matched final scores toward the comparison target.`;
            residualStatus.textContent = report.status === 'sample_ready'
                ? `${report.matched_games} matched final scores in the score forecast comparison.`
                : `${count} ${report.pending_games} captured games await final scores.`;
            const forecasts = [
                [report.model_version, 'Market Residual'],
                ['market_blend', 'Market Blend'],
                ['raw_market', 'Same-time market line'],
            ];
            const metricCell = (metric, id) => {
                const mae = metric.mae[id].toFixed(3);
                const comparison = metric.comparisons[id];
                if (!comparison) return mae;
                const delta = comparison.mae_difference.toFixed(3);
                const interval = comparison.weekly_block_ci95;
                const range = interval
                    ? `${interval[0].toFixed(3)} to ${interval[1].toFixed(3)}`
                    : 'interval available after two weeks';
                return `${mae}<br><small>Difference ${delta}, ${range}</small>`;
            };
            residualResults.hidden = report.matched_games === 0;
            residualPerformance.innerHTML = report.matched_games > 0
                ? forecasts.map(([id, label]) => `<tr><th scope="row">${label}</th><td>${metricCell(report.metrics.margin, id)}</td><td>${metricCell(report.metrics.total, id)}</td></tr>`).join('')
                : '';
        } catch {
            residualResults.hidden = true;
            residualStatus.textContent = 'Live comparison is unavailable.';
        }
    }

    async function loadWeeklyPerformance(season, week) {
        if (!season || !week) {
            performanceMessage.textContent = 'Weekly performance unavailable until a season and week are loaded.';
            performanceBody.innerHTML = '<tr><td colspan="8">Unavailable</td></tr>';
            return;
        }
        performanceMessage.textContent = 'Loading weekly performance...';
        performanceBody.innerHTML = '<tr><td colspan="8">Loading...</td></tr>';
        try {
            const response = await fetch(`${apiBase}/api/v1/nfl/week-performance?season=${encodeURIComponent(season)}&week=${encodeURIComponent(week)}`);
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error(data.error || 'Unable to load weekly performance');
            renderWeeklyPerformance(data.performance);
        } catch (error) {
            performanceMessage.textContent = `Unable to load weekly performance: ${error.message}`;
            performanceBody.innerHTML = '<tr><td colspan="8">Unavailable</td></tr>';
        }
    }

    function adminRefreshToken() {
        const saved = window.sessionStorage.getItem('nflAdminRefreshToken') || '';
        const token = window.prompt('Admin token required to rebuild upcoming predictions. Leave blank to cancel.', saved);
        if (!token) return null;
        window.sessionStorage.setItem('nflAdminRefreshToken', token);
        return token;
    }

    async function loadUpcoming(forceRefresh = false) {
        const requestId = ++upcomingRequestId;
        resetProgress();
        const token = forceRefresh ? adminRefreshToken() : null;
        if (forceRefresh && !token) {
            message.textContent = 'Admin refresh cancelled. Showing the last cached upcoming predictions.';
            return loadUpcoming(false);
        }
        message.textContent = forceRefresh ? 'Admin refresh requested; rebuilding upcoming predictions...' : 'Loading cached upcoming-week forecast...';
        tableBody.innerHTML = '<tr><td colspan="12">Forecast is still being computed...</td></tr>';
        showProgress(10, message.textContent);
        refreshButton.disabled = true;

        const poll = async () => {
            try {
                const url = `${apiBase}/api/nfl/upcoming?scope=upcoming&roster_basis=${encodeURIComponent(selectedRosterBasis)}${forceRefresh ? '&refresh=1' : ''}`;
                const { response, data } = await fetchJsonWithTimeout(
                    url,
                    forceRefresh ? { headers: { 'X-NFL-Refresh-Token': token } } : {},
                    15000,
                );
                if (requestId !== upcomingRequestId) return;
                if (!response.ok || !data.success) throw new Error(data.error || 'Unable to load upcoming predictions');

                const waitingForForecast = data.ready === false && (data.refresh_scheduled || data.status === 'computing');
                if (data.status === 'failed') {
                    showForecastFailure(data.message);
                    return;
                }
                if (waitingForForecast || (data.status === 'computing' && !data.cache_hit)) {
                    showProgress(Math.max(10, Math.min(95, Number(data.progress) || 15)), data.message || 'Forecast is still being computed.');
                    tableBody.innerHTML = '<tr><td colspan="12">Forecast is still being computed...</td></tr>';
                    renderModelSignals([]);
                    pollTimer = window.setTimeout(() => {
                        pollTimer = null;
                        poll();
                    }, 2500);
                    return;
                }
                if (data.ready === false) {
                    stopTimers();
                    progressPanel.hidden = true;
                    message.textContent = data.message || 'Upcoming forecast cache is not ready. Use Refresh Upcoming Predictions to rebuild it.';
                    tableBody.innerHTML = '<tr><td colspan="12">Forecast cache is not ready.</td></tr>';
                    if (rosterComparisonBody) rosterComparisonBody.innerHTML = '<tr><td colspan="13">Forecast cache is not ready.</td></tr>';
                    renderModelSignals([]);
                    return;
                }

                if (!rosterBasisExplicit && selectedRosterBasis === 'active' && Number(data.availability_adjustment_count || 0) === 0) {
                    selectedRosterBasis = 'static';
                    setRosterBasisButtons();
                    updateRosterBasisUrl();
                    pollTimer = window.setTimeout(() => {
                        pollTimer = null;
                        poll();
                    }, 0);
                    return;
                }

                if (data.roster_basis === 'comparison') {
                    renderRosterComparison(data);
                } else {
                    renderGames(data);
                }
                populatePerformanceWeekSelector(data.season, data.week);
                loadWeeklyPerformance(data.season, performanceWeekSelect.value || data.week);
                if (shouldTrackBackgroundRefresh(data)) {
                    showBackgroundRefreshProgress(data);
                    pollTimer = window.setTimeout(() => {
                        pollTimer = null;
                        poll();
                    }, 2500);
                    return;
                }
                stopTimers();
            } catch (error) {
                if (requestId !== upcomingRequestId) return;
                if (error.name === 'AbortError') {
                    try {
                        const status = await fetchUpcomingStatus();
                        if (requestId !== upcomingRequestId) return;
                        if (status.status === 'failed') {
                            showForecastFailure(status.message || 'Forecast refresh failed. Please try again shortly.');
                            return;
                        }
                        showProgress(
                            Math.max(10, Math.min(95, Number(status.progress) || 15)),
                            status.message || 'Forecast request is still waiting on the server. Keeping this progress tracker visible and retrying...',
                        );
                    } catch (_statusError) {
                        if (requestId !== upcomingRequestId) return;
                        showProgress(15, 'Forecast request is still waiting on the server. Keeping this progress tracker visible and retrying...');
                    }
                    pollTimer = window.setTimeout(() => {
                        pollTimer = null;
                        poll();
                    }, 5000);
                    return;
                }
                stopTimers();
                progressPanel.hidden = true;
                message.textContent = `Unable to load upcoming predictions: ${error.message}`;
                tableBody.innerHTML = '<tr><td colspan="12">Unavailable</td></tr>';
                renderModelSignals([]);
            } finally {
                if (requestId === upcomingRequestId) refreshButton.disabled = false;
            }
        };

        await poll();
    }

    performanceWeekSelect.addEventListener('change', () => {
        if (!displayedSeason) return;
        loadWeeklyPerformance(displayedSeason, performanceWeekSelect.value);
    });
    rosterBasisButtons.forEach((button) => {
        button.addEventListener('click', () => {
            const basis = button.dataset.rosterBasis;
            if (!['static', 'active', 'comparison'].includes(basis) || basis === selectedRosterBasis) return;
            selectedRosterBasis = basis;
            rosterBasisExplicit = true;
            setRosterBasisButtons();
            updateRosterBasisUrl();
            loadUpcoming(false);
        });
    });
    refreshButton.addEventListener('click', () => loadUpcoming(true));
    document.addEventListener('click', (event) => {
        const chip = event.target.closest('.upcoming-roster-hover');
        if (!chip) {
            closeRosterTooltips();
            return;
        }
        const willOpen = !chip.classList.contains('is-open');
        closeRosterTooltips(chip);
        chip.classList.toggle('is-open', willOpen);
        if (!willOpen) chip.blur();
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') closeRosterTooltips();
    });
    setRosterBasisButtons();
    updateRosterBasisUrl();
    loadPickTrial();
    loadMarketResidualPerformance();
    loadUpcoming(false);
});
