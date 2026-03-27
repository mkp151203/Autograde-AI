/* ═══════════════════════════════════════════════════════════════════════════
   AI Classroom Assistant — Main JavaScript
   ═══════════════════════════════════════════════════════════════════════════ */

document.addEventListener('DOMContentLoaded', () => {
    initTabs();
    initSidebarToggle();
    initFilters();
    initToast();
    initHeaderSearch();
});

/* ── Tab Switching ────────────────────────────────────────────────────────── */
function initTabs() {
    const tabs = document.querySelectorAll('.tab[data-tab]');
    tabs.forEach(tab => {
        tab.addEventListener('click', () => {
            const targetId = tab.dataset.tab;
            const parent = tab.closest('.tabs') || tab.parentElement;

            // Deactivate all tabs in this group
            parent.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
            tab.classList.add('active');

            // Find all tab-content siblings
            const contentContainer = parent.parentElement;
            contentContainer.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));

            const target = document.getElementById(targetId);
            if (target) {
                target.classList.add('active');
            }
        });
    });
}

/* ── Sidebar Toggle (Mobile) ─────────────────────────────────────────────── */
function initSidebarToggle() {
    const toggle = document.getElementById('sidebar-toggle');
    const sidebar = document.getElementById('sidebar');

    if (!toggle || !sidebar) return;

    // Show toggle on mobile
    function checkWidth() {
        if (window.innerWidth <= 768) {
            toggle.style.display = 'flex';
        } else {
            toggle.style.display = 'none';
            sidebar.classList.remove('open');
        }
    }

    checkWidth();
    window.addEventListener('resize', checkWidth);

    toggle.addEventListener('click', () => {
        sidebar.classList.toggle('open');
    });

    // Close sidebar when clicking outside on mobile
    document.addEventListener('click', (e) => {
        if (window.innerWidth <= 768 &&
            sidebar.classList.contains('open') &&
            !sidebar.contains(e.target) &&
            !toggle.contains(e.target)) {
            sidebar.classList.remove('open');
        }
    });
}

/* ── Submission Filters ───────────────────────────────────────────────────── */
function initFilters() {
    const statusFilter = document.getElementById('status-filter');
    if (!statusFilter) return;

    statusFilter.addEventListener('change', () => {
        const value = statusFilter.value;
        const rows = document.querySelectorAll('#submissions-tbody tr');

        rows.forEach(row => {
            const status = row.dataset.status;
            if (value === 'all' || status === value) {
                row.style.display = '';
            } else {
                row.style.display = 'none';
            }
        });
    });
}

/* ── Global Header Search ────────────────────────────────────────────────── */
function initHeaderSearch() {
    const form = document.getElementById('global-search-form');
    const input = document.getElementById('global-header-search');
    const pageContent = document.querySelector('.page-content');

    if (!form || !input || !pageContent) return;

    function searchableTargets() {
        return Array.from(pageContent.querySelectorAll(
            '.data-table tbody tr, .course-card, .focus-card, .similarity-pair, .resource-item, .saved-resource-card, .resource-result-card'
        ));
    }

    function clearTargetFiltering() {
        searchableTargets().forEach(el => el.removeAttribute('data-header-search-hidden'));
        clearNavHighlights();
        input.title = '';
    }

    function clearNavHighlights() {
        document.querySelectorAll('.sidebar-link.search-match').forEach(link => {
            link.classList.remove('search-match');
        });
    }

    function highlightNavMatches(query) {
        clearNavHighlights();
        if (!query) return 0;

        const links = Array.from(document.querySelectorAll('.sidebar-link'));
        let count = 0;

        links.forEach(link => {
            const text = (link.textContent || '').toLowerCase();
            if (text.includes(query)) {
                link.classList.add('search-match');
                count += 1;
            }
        });

        return count;
    }

    function applySearch(query) {
        const q = (query || '').trim().toLowerCase();
        const targets = searchableTargets();

        if (!q) {
            clearTargetFiltering();
            return { pageMatches: 0, navMatches: 0 };
        }

        let pageMatches = 0;
        targets.forEach(el => {
            const haystack = (el.textContent || '').toLowerCase();
            const matched = haystack.includes(q);
            if (matched) {
                el.removeAttribute('data-header-search-hidden');
                pageMatches += 1;
            } else {
                el.setAttribute('data-header-search-hidden', '1');
            }
        });

        const navMatches = highlightNavMatches(q);
        input.title = `${pageMatches} page result${pageMatches === 1 ? '' : 's'}`;

        return { pageMatches, navMatches };
    }

    function flashMatch(target) {
        target.classList.add('header-search-hit');
        setTimeout(() => target.classList.remove('header-search-hit'), 1400);
    }

    function firstVisibleTarget() {
        return searchableTargets().find(el => !el.hasAttribute('data-header-search-hidden'));
    }

    function submitSearch() {
        const q = input.value.trim();
        if (!q) {
            clearTargetFiltering();
            return;
        }

        const { pageMatches, navMatches } = applySearch(q);
        const firstPageMatch = firstVisibleTarget();

        if (firstPageMatch) {
            firstPageMatch.scrollIntoView({ behavior: 'smooth', block: 'center' });
            flashMatch(firstPageMatch);
            if (typeof showToast === 'function') {
                showToast(`Found ${pageMatches} match${pageMatches === 1 ? '' : 'es'} on this page`, 'success');
            }
            return;
        }

        if (navMatches > 0) {
            const firstNavMatch = document.querySelector('.sidebar-link.search-match');
            if (firstNavMatch && firstNavMatch.href) {
                window.location.href = firstNavMatch.href;
                return;
            }
        }

        if (typeof showToast === 'function') {
            showToast('No matching results found', 'warning');
        }
    }

    input.addEventListener('input', () => {
        applySearch(input.value);
    });

    input.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
            input.value = '';
            clearTargetFiltering();
            return;
        }

        if (event.key === 'Enter') {
            event.preventDefault();
            submitSearch();
        }
    });

    form.addEventListener('submit', (event) => {
        event.preventDefault();
        submitSearch();
    });
}

/* ── Toast Notification ───────────────────────────────────────────────────── */
let toastContainer = null;

function initToast() {
    toastContainer = document.createElement('div');
    toastContainer.style.cssText = `
        position: fixed;
        bottom: 24px;
        right: 24px;
        z-index: 9999;
        display: flex;
        flex-direction: column;
        gap: 8px;
    `;
    document.body.appendChild(toastContainer);
}

function showToast(message, type = 'info') {
    const toast = document.createElement('div');

    const colors = {
        success: { bg: 'rgba(16, 185, 129, 0.15)', border: '#10b981', text: '#10b981' },
        error: { bg: 'rgba(244, 63, 94, 0.15)', border: '#f43f5e', text: '#f43f5e' },
        warning: { bg: 'rgba(245, 158, 11, 0.15)', border: '#f59e0b', text: '#f59e0b' },
        info: { bg: 'rgba(99, 102, 241, 0.15)', border: '#6366f1', text: '#6366f1' },
    };

    const c = colors[type] || colors.info;

    toast.style.cssText = `
        background: ${c.bg};
        border: 1px solid ${c.border};
        color: ${c.text};
        padding: 0.75rem 1.25rem;
        border-radius: 10px;
        font-size: 0.88rem;
        font-weight: 500;
        font-family: 'Inter', sans-serif;
        backdrop-filter: blur(12px);
        box-shadow: 0 4px 16px rgba(0,0,0,0.3);
        animation: fadeIn 0.3s ease-out;
        display: flex;
        align-items: center;
        gap: 0.5rem;
        min-width: 250px;
    `;

    const icons = {
        success: '✓',
        error: '✕',
        warning: '⚠',
        info: 'ℹ',
    };

    toast.innerHTML = `<span style="font-size: 1.1rem;">${icons[type] || icons.info}</span> ${message}`;
    toastContainer.appendChild(toast);

    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateX(20px)';
        toast.style.transition = 'all 0.3s ease-out';
        setTimeout(() => toast.remove(), 300);
    }, 3000);
}

/* ── Mock Functions for Demo ──────────────────────────────────────────────── */
function analyzeAll() {
    showToast('Analyzing all submissions with AI...', 'info');

    setTimeout(() => {
        showToast('Analysis complete! 2 flags raised.', 'warning');
    }, 2000);
}

// gradeAll is now handled by the assignment_view.html page-specific JavaScript
// This remains for backwards compatibility on pages without the new grading modal
function gradeAll() {
    // Check if the new openGradingModal function exists (from assignment_view.html)
    if (typeof openGradingModal === 'function') {
        openGradingModal();
    } else {
        showToast('AI grading in progress...', 'info');
        setTimeout(() => {
            showToast('All submissions graded successfully!', 'success');
        }, 2500);
    }
}
