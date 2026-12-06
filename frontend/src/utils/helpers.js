/**
 * Shared formatting, domain taxonomy, and mapping utilities for BharatCRS.
 */
import {
  CarFront,
  Droplets,
  Zap,
  Trash2,
  Hospital,
  AlertTriangle,
  Building2,
  ClipboardList,
  CircleHelp,
} from 'lucide-react';

export function formatDate(isoString) {
  if (!isoString) return 'N/A';
  try {
    return new Date(isoString).toLocaleDateString('en-IN', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  } catch {
    return isoString;
  }
}

export function formatDateTime(isoString) {
  if (!isoString) return 'N/A';
  try {
    return new Date(isoString).toLocaleString('en-IN', {
      day: 'numeric',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return isoString;
  }
}

export function timeAgo(isoString) {
  if (!isoString) return 'Unknown';
  try {
    const diff = Date.now() - new Date(isoString).getTime();
    const mins = Math.floor(diff / 60000);
    if (mins < 1) return 'Just now';
    if (mins < 60) return `${mins}m ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    if (days < 30) return `${days}d ago`;
    return formatDate(isoString);
  } catch {
    return 'Unknown';
  }
}

export function formatSlug(str) {
  if (!str) return '';
  return String(str)
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (l) => l.toUpperCase());
}

export function getSlaCountdown(deadlineIso, status) {
  if (!deadlineIso) return { text: 'No SLA set', tone: 'neutral', overdue: false };
  if (String(status).toLowerCase() === 'resolved') {
    return { text: 'Completed', tone: 'success', overdue: false };
  }
  const diff = new Date(deadlineIso).getTime() - Date.now();
  if (Number.isNaN(diff)) return { text: 'Invalid date', tone: 'neutral', overdue: false };
  if (diff < 0) {
    const overdueHours = Math.abs(Math.floor(diff / 3600000));
    return {
      text: overdueHours >= 24 ? `${Math.floor(overdueHours / 24)}d overdue` : `${overdueHours || 1}h overdue`,
      tone: 'danger',
      overdue: true,
    };
  }
  const hrs = Math.floor(diff / 3600000);
  if (hrs < 6) return { text: `${Math.max(1, hrs)}h left`, tone: 'danger', overdue: false };
  if (hrs < 24) return { text: `${hrs}h left`, tone: 'warning', overdue: false };
  return { text: `${Math.floor(hrs / 24)}d ${hrs % 24}h left`, tone: 'success', overdue: false };
}

export const DOMAIN_ICONS = {
  'Core Infrastructure & Public Works': CarFront,
  'Sanitation, Environment & Parks': Trash2,
  'Transportation & Traffic': CarFront,
  'Social Infrastructure & Public Health': Hospital,
  'Emergency, Safety & Accountability': AlertTriangle,
  'Urban Planning & Real Estate': Building2,
  Miscellaneous: CircleHelp,
  Roads: CarFront,
  Water: Droplets,
  Electricity: Zap,
  Sanitation: Trash2,
  Drainage: Droplets,
  Infrastructure: Building2,
};

export const ISSUE_CATEGORIES = [
  { id: 'Roads', label: 'Roads & Potholes', domain: 'Core Infrastructure & Public Works', subDomain: 'Roads', dept: 'BBMP Roads Department' },
  { id: 'Sanitation', label: 'Sanitation & Waste', domain: 'Sanitation, Environment & Parks', subDomain: 'Garbage & Waste', dept: 'BBMP Sanitation' },
  { id: 'Water Supply', label: 'Water Supply', domain: 'Core Infrastructure & Public Works', subDomain: 'Water Supply', dept: 'BWSSB' },
  { id: 'Electricity', label: 'Electricity & Streetlights', domain: 'Core Infrastructure & Public Works', subDomain: 'Street Lighting', dept: 'BESCOM' },
  { id: 'Drainage', label: 'Drainage & Sewage', domain: 'Core Infrastructure & Public Works', subDomain: 'Drainage/Sewerage', dept: 'BWSSB' },
  { id: 'Public Infrastructure', label: 'Public Infrastructure & Safety', domain: 'Transportation & Traffic', subDomain: 'Pedestrian Safety', dept: 'BBMP Roads Department' },
];

export const BANGALORE_WARDS = [
  { ward_id: 1,  name: 'Yelahanka',         lat: 13.1007, lon: 77.5963 },
  { ward_id: 2,  name: 'Hebbal',             lat: 13.0355, lon: 77.5912 },
  { ward_id: 3,  name: 'Malleshwaram',       lat: 13.0033, lon: 77.5700 },
  { ward_id: 4,  name: 'Rajajinagar',        lat: 12.9918, lon: 77.5500 },
  { ward_id: 5,  name: 'Basaveshwara Nagar', lat: 12.9972, lon: 77.5479 },
  { ward_id: 6,  name: 'Shivajinagar',       lat: 12.9839, lon: 77.6005 },
  { ward_id: 7,  name: 'Frazer Town',        lat: 12.9872, lon: 77.6155 },
  { ward_id: 8,  name: 'Indiranagar',        lat: 12.9716, lon: 77.6412 },
  { ward_id: 9,  name: 'Koramangala',        lat: 12.9352, lon: 77.6245 },
  { ward_id: 10, name: 'BTM Layout',         lat: 12.9166, lon: 77.6101 },
  { ward_id: 11, name: 'Jayanagar',          lat: 12.9308, lon: 77.5832 },
  { ward_id: 12, name: 'Banashankari',       lat: 12.9256, lon: 77.5468 },
  { ward_id: 13, name: 'JP Nagar',           lat: 12.9077, lon: 77.5832 },
  { ward_id: 14, name: 'Electronic City',    lat: 12.8399, lon: 77.6770 },
  { ward_id: 15, name: 'HSR Layout',         lat: 12.9116, lon: 77.6474 },
  { ward_id: 16, name: 'Whitefield',         lat: 12.9698, lon: 77.7499 },
  { ward_id: 17, name: 'KR Puram',           lat: 13.0074, lon: 77.6960 },
  { ward_id: 18, name: 'Mahadevapura',       lat: 12.9857, lon: 77.7062 },
  { ward_id: 19, name: 'Yeshwanthpur',       lat: 13.0233, lon: 77.5494 },
  { ward_id: 20, name: 'Dasarahalli',        lat: 13.0444, lon: 77.5110 },
  { ward_id: 21, name: 'Bommanahalli',       lat: 12.8986, lon: 77.6485 },
];

export const DEPARTMENTS = [
  'BBMP Roads Department',
  'BWSSB',
  'BESCOM',
  'BBMP Sanitation',
  'Public Health Department',
  'BBMP Parks',
  'Traffic Police',
  'BMTC/BMRCL',
  'BDA',
  'Child Welfare & Health Unit',
  'Health Department',
  'Education Department',
  'Fire & Safety Department',
  'Disaster Management',
  'Vigilance Department',
];

export function getWardName(wardId) {
  if (!wardId) return 'Bangalore';
  const match = BANGALORE_WARDS.find((w) => w.ward_id === Number(wardId));
  return match ? `Ward ${match.ward_id} · ${match.name}` : `Ward ${wardId}`;
}

export function getFriendlyCategory(c) {
  const sub = c?.domain_classification?.sub_domain || '';
  const dom = c?.domain_classification?.primary_domain || '';
  if (sub && sub !== 'N/A') return sub;
  if (dom) return dom.split('&')[0].trim();
  return 'Civic Issue';
}

export function resolveMediaUrl(path) {
  if (!path) return null;
  if (path.startsWith('http://') || path.startsWith('https://') || path.startsWith('data:') || path.startsWith('blob:')) {
    return path;
  }
  const apiBase = import.meta.env.VITE_API_URL || 'http://localhost:8000/api';
  const origin = apiBase.replace(/\/api\/?$/, '');
  return `${origin}${path.startsWith('/') ? path : `/${path}`}`;
}

/**
 * Normalizes a backend complaint document into a flat UI-friendly view model
 * while preserving the original raw document under `_raw`.
 */
export function mapComplaint(c) {
  if (!c) return null;
  const meta = c.common_metadata || {};
  const spatio = c.spatio_temporal_core || {};
  const loc = spatio.location || {};
  const adminUnit = spatio.administrative_unit || {};
  const norm = c.normalized_input || {};
  const domain = c.domain_classification || {};
  const priority = c.priority_assessment || {};
  const gov = c.governance_and_sla || {};
  const trace = c.agent_traceability || {};

  const wardId = adminUnit.ward_id || null;
  const submissionTs = meta.submission_timestamp || new Date().toISOString();
  const slaHours = gov.sla_hours || 48;
  const slaDeadline = gov.sla_deadline || new Date(new Date(submissionTs).getTime() + slaHours * 3600000).toISOString();

  return {
    id: meta.report_id || c._id || 'UNKNOWN',
    status: meta.status || 'Pending',
    priority: priority.priority_class || 'Medium',
    priorityScore: priority.priority_score ?? 5.0,
    severity: domain.severity_level ?? 5,
    title: meta.title || norm.issue_summary || norm.raw_text || 'Civic Complaint',
    description: norm.raw_text || meta.raw_text || '',
    summary: norm.issue_summary || '',
    domain: domain.primary_domain || 'Core Infrastructure & Public Works',
    subdomain: domain.sub_domain || 'General',
    category: getFriendlyCategory(c),
    issue_type: domain.issue_type || '',
    department: gov.assigned_department || domain.assigned_department || 'Unassigned',
    ward_id: wardId,
    ward: getWardName(wardId),
    address: loc.address || '',
    area: loc.area || '',
    landmark: loc.landmark || '',
    lat: loc.latitude,
    lon: loc.longitude,
    upvotes: meta.community_upvotes ?? 0,
    submittedAt: submissionTs,
    resolvedAt: meta.resolved_at || c.resolved_at || null,
    slaHours,
    slaDeadline,
    citizen_id: meta.user_id || meta.citizen_id || 'Anonymous',
    photoUrl: resolveMediaUrl(meta.photo_url),
    resolutionPhotoUrl: resolveMediaUrl(meta.resolution_photo_url),
    resolutionRemarks: meta.resolution_remarks || meta.resolution_text || '',
    officerRemarks: meta.officer_remarks || '',
    internalNotes: meta.internal_notes || [],
    citizenFeedback: meta.citizen_feedback || null,
    reasoning: domain.perception_reasoning || trace.decision_explanation || '',
    rulesTriggered: trace.rules_triggered || [],
    escalationFlag: Boolean(c.escalation_flag || meta.status === 'ESCALATED'),
    _raw: c,
  };
}

export function exportToCsv(filename, rows, headers) {
  if (!rows || !rows.length) return;
  const cols = headers || Object.keys(rows[0]);
  const csvLines = [
    cols.join(','),
    ...rows.map((r) =>
      cols
        .map((k) => `"${String(r[k] ?? '').replace(/"/g, '""')}"`)
        .join(',')
    ),
  ];
  const blob = new Blob([csvLines.join('\n')], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${filename}_${new Date().toISOString().split('T')[0]}.csv`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export function getDomainIcon(domain) {
  return DOMAIN_ICONS[domain] || ClipboardList;
}
