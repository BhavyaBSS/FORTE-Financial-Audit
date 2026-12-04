import { useEffect } from 'react';
import { useLocation } from 'react-router-dom';
import { useJob, useUi } from '../store/useJob';
import { readForcedZone, zoneKey } from './zone';

/** Makes sure the report for `jobId` is in the store (a deep link can land on the benchmark or forecast page first) and keeps the header zone in sync. */
export function useReport(jobId: string) {
  const { report, loading, error, loadReport } = useJob();
  const setZone = useUi((s) => s.setZone);
  const loc = useLocation();
  useEffect(() => {
    if (!report || report.jobId !== jobId) void loadReport(jobId);
  }, [jobId, report, loadReport]);
  const forced = readForcedZone(loc.search);
  const real = report && report.jobId === jobId ? zoneKey(report.zscore.zone) : null;
  useEffect(() => {
    setZone(forced ?? real, forced);
    return () => setZone(null, null);
  }, [forced, real, setZone]);
  return { report: report && report.jobId === jobId ? report : null, loading, error };
}
