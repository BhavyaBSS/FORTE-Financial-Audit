import { Navigate, Route, Routes } from 'react-router-dom';
import Layout from './components/Layout';
import Landing from './routes/Landing';
import About from './routes/About';
import Upload from './routes/Upload';
import Analyzing from './routes/Analyzing';
import Report from './routes/Report';
import BenchmarkPage from './routes/Benchmark';
import ForecastPage from './routes/Forecast';

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<Landing />} />
        <Route path="/about" element={<About />} />
        <Route path="/upload" element={<Upload />} />
        <Route path="/analyzing/:jobId" element={<Analyzing />} />
        <Route path="/report/:jobId" element={<Report />} />
        <Route path="/report/:jobId/benchmark" element={<BenchmarkPage />} />
        <Route path="/report/:jobId/forecast" element={<ForecastPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
