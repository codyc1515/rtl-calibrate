"""Apply fail-closed, reviewable changes to the audited upstream CellSearch."""
from pathlib import Path
import sys

root = Path(sys.argv[1])

def replace(path, old, new, expected=1):
    p = root / path
    s = p.read_text()
    if s.count(old) != expected:
        raise RuntimeError(f"Upstream source changed: {path}: {old[:70]!r}")
    p.write_text(s.replace(old, new))

# C++11 complex accessors return values; construct the coefficient explicitly.
replace('include/dsp.h', '    coeff.real()=cos(k*t);\n    coeff.imag()=sin(k*t);',
        '    coeff=std::complex<double>(cos(k*t),sin(k*t));', expected=2)
replace('src/CellSearch.cpp', '#include <stdlib.h>', '#include <stdlib.h>\n#include <algorithm>\n#include <cstdint>\n#include <cmath>')
replace('include/common.h.in', 'typedef char int8;', 'typedef signed char int8;')
replace('src/CellSearch.cpp', '  double fs_programmed;', '  double fs_programmed=1920000;')
replace('src/CellSearch.cpp', '    double fc_programmed;', '    double fc_programmed=fc_requested;')
replace('include/common.h.in', '    double pss_pow;', '    double pss_pow;\n    double detection_margin_db;')
replace('src/searcher.cpp', '    cell.pss_pow=peak_pow;', '    cell.pss_pow=peak_pow;\n    cell.detection_margin_db=10*log10(peak_pow/Z_th1(peak_ind));')
replace('include/common.h.in', '#define ABORT(A) endwin(); usleep(100); exit(A)', '#define ABORT(A) usleep(100); exit(A)')
# Remove the old E4000-specific PLL calculation and unexplained +58 Hz fudge.
p = root / 'src/capbuf.cpp'
s = p.read_text()
a = s.index('    // Calculate the actual center frequency that was programmed.')
b = s.index('    // Reset the buffer', a)
p.write_text(s[:a] + '    fc_programmed=fc_requested;\n\n' + s[b:])
replace('src/CellSearch.cpp', '  int32 device_index=device_index_cmdline;', '''  int32 device_index=device_index_cmdline;
  const char *serial=getenv("RTL_SERIAL");
  if (!serial || !*serial) { cerr << "RTL_SERIAL is required" << endl; ABORT(-1); }
  device_index=rtlsdr_get_index_by_serial(serial);
''')
replace('src/CellSearch.cpp', '  // Sampling frequency\n', '''  char vendor[256], product[256], actual_serial[256];
  if (rtlsdr_get_usb_strings(dev,vendor,product,actual_serial)<0 || string(actual_serial)!=serial) {
    cerr << "Device identity changed" << endl; ABORT(-1);
  }
  const int applied_ppm=getenv("RTL_APPLIED_PPM") ? atoi(getenv("RTL_APPLIED_PPM")) : 0;
  if (applied_ppm && rtlsdr_set_freq_correction(dev,applied_ppm)<0) {
    cerr << "Failed to apply librtlsdr correction" << endl; ABORT(-1);
  }
  // Sampling frequency
''')
replace('src/CellSearch.cpp', '    if (n_read>2880000*2)', '''    const double warm=getenv("RTL_WARMUP_SECONDS") ? atof(getenv("RTL_WARMUP_SECONDS")) : 0;
    if (n_read>1920000.0*2*std::max(1.5,warm))''')
replace('src/CellSearch.cpp', '  uint32 n_read=0;', '  uint64_t n_read=0;')
# Emit each CRC-valid observation immediately, preserving full precision and allowing
# bounded single-frequency subprocesses. Never parse the human summary table.
replace('src/CellSearch.cpp', '      ++iterator;\n', '''      cout << "RTL_CAL_CELL {\\"schema\\":1,\\"frequency_hz\\":" << setprecision(17)
           << (*iterator).fc_requested << ",\\"pci\\":" << (*iterator).n_id_cell()
           << ",\\"offset_hz\\":" << (*iterator).freq_superfine
           << ",\\"pss_power_db\\":" << db10((*iterator).pss_pow)
           << ",\\"detection_margin_db\\":" << (*iterator).detection_margin_db
           << ",\\"mib_crc_ok\\":true}" << endl;
      ++iterator;
''')
# Give PLL/AGC time to settle after each retune, then discard queued USB data.
replace('src/capbuf.cpp', '    // Reset the buffer\n', '''    const double settle=getenv("RTL_TUNE_SETTLE_SECONDS") ? atof(getenv("RTL_TUNE_SETTLE_SECONDS")) : 0.05;
    if (settle>0) usleep((useconds_t)(settle*1e6));
    // Reset the buffer
''')

# Optional persistent protocol: reuse USB, tuner AGC and FFT state between probes.
replace('src/CellSearch.cpp', '  // Generate a list of center frequencies that should be searched and also',
'''  const bool server=getenv("RTL_CAL_SERVER") && string(getenv("RTL_CAL_SERVER"))=="1";
  if (server) cout << "RTL_CAL_READY 1" << endl;
  do {
    if (server) {
      string command;
      if (!getline(cin,command)) break;
      istringstream request(command);
      double frequency, uncertainty;
      int applied;
      string extra;
      if (!(request >> frequency >> applied >> uncertainty) || (request >> extra)
          || !std::isfinite(frequency) || frequency<1e6 || frequency>4294967295.0
          || frequency/100e3!=floor(frequency/100e3)
          || !std::isfinite(uncertainty) || uncertainty<0 || uncertainty>1000
          || applied < -1000 || applied > 1000) {
        cerr << "Invalid calibration request" << endl; ABORT(-1);
      }
      freq_start=frequency;
      freq_end=frequency;
      ppm=uncertainty;
      if (!use_recorded_data && rtlsdr_get_freq_correction(dev)!=applied) {
        if (rtlsdr_set_freq_correction(dev,applied)<0) {
          cerr << "Failed to change librtlsdr correction" << endl; ABORT(-1);
        }
      }
    }
  // Generate a list of center frequencies that should be searched and also''')
replace('src/CellSearch.cpp', '  // Successful exit.\n  return 0;', '''    if (server) cout << "RTL_CAL_DONE 1" << endl;
  } while (server);
  if (dev) rtlsdr_close(dev);
  // Successful exit.
  return 0;''')

# Build only the headless binary with a modern, multiarch-aware CMake definition.
(root / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.16)
project(CellSearch LANGUAGES CXX)
set(CMAKE_CXX_STANDARD 11)
find_package(PkgConfig REQUIRED)
pkg_check_modules(DEPS REQUIRED IMPORTED_TARGET itpp fftw3 librtlsdr)
find_package(Boost REQUIRED COMPONENTS thread system)
find_package(LAPACK REQUIRED)
set(CellSearch_MAJOR_VERSION 1)
set(CellSearch_MINOR_VERSION 0)
set(CellSearch_PATCH_LEVEL 0)
configure_file(include/common.h.in include/common.h)
add_executable(CellSearch src/CellSearch.cpp src/capbuf.cpp src/constants.cpp
 src/itpp_ext.cpp src/macros.cpp src/searcher.cpp src/common.cpp src/dsp.cpp
 src/lte_lib.cpp src/from_osmocom.cpp)
target_include_directories(CellSearch PRIVATE include ${CMAKE_CURRENT_BINARY_DIR}/include)
target_link_libraries(CellSearch PRIVATE PkgConfig::DEPS Boost::thread Boost::system ${LAPACK_LIBRARIES})
install(TARGETS CellSearch DESTINATION bin)
''')
