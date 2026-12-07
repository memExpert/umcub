# The build matrix as CTest tests: every bootloader configuration
# (matrix/configs.txt), the presets, the example applications, the application
# library without CMake, the checks, the host tests and the link e2e.
#
#   cmake -S tests -B build/matrix -G Ninja && ctest --test-dir build/matrix -j4
#   ctest --test-dir build/matrix -R bluepill        (some), --rerun-failed, --output-junit report.xml
#
# tools/build/build_matrix.sh does the same and prints the size summary.
# Logs: build/matrix/<name>.*.log; build trees: build/matrix/<name>/.
cmake_minimum_required(VERSION 3.22)
project(umcub_matrix NONE)
include(CTest)      # DartConfiguration.tcl: IDEs run `ctest -T test`

get_filename_component(UMCUB_ROOT "${CMAKE_CURRENT_LIST_DIR}/.." ABSOLUTE)
find_program(UMCUB_PY NAMES python3 python HINTS "${UMCUB_ROOT}/.venv/bin" NO_DEFAULT_PATH)
if(NOT UMCUB_PY)
  find_program(UMCUB_PY NAMES python3 python REQUIRED)
endif()
set(RUN "${UMCUB_PY}" "${UMCUB_ROOT}/tests/matrix/run.py" --out "${CMAKE_BINARY_DIR}")
set(_order)       # test names in matrix order, for the summary of build_matrix.sh

macro(_umcub_test name)
  add_test(NAME ${name} COMMAND ${ARGN} WORKING_DIRECTORY "${UMCUB_ROOT}")
  list(APPEND _order ${name})
endmacro()

_umcub_test(layers ${RUN} check layers -- "${UMCUB_PY}" tools/build/check_layers.py)
_umcub_test(paths ${RUN} check paths -- "${UMCUB_PY}" tools/build/check_paths.py)
_umcub_test(kconfig-generated ${RUN} check kconfig-generated -- "${UMCUB_PY}" tools/build/gen_kconfig.py --check)
_umcub_test(docs ${RUN} check docs -- "${UMCUB_PY}" tools/build/check_docs.py --fast)

# Bootloader configurations: configure, build, no warnings.
file(STRINGS matrix/configs.txt _lines REGEX "^[^#]")
foreach(_l IN LISTS _lines)
  string(REGEX MATCH "^[^|]+" _name "${_l}")
  _umcub_test(${_name} ${RUN} config "${_l}")
endforeach()
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS matrix/configs.txt)

# CMake presets (bootloader + the board's example applications in one tree):
# every target links, warning-free, a .map next to each .elf.
foreach(_p h755-cm7 h755-per-core-cm4 bluepill-usb blackpill)
  _umcub_test(preset-${_p} ${RUN} preset ${_p})
endforeach()

# Example applications: name, board, core, image. Signed, and the ELF signs
# like its objcopy binary.
foreach(_e "h755_cm7_app|nucleo_h755zi_q|cm7|0" "h755_cm4_app|nucleo_h755zi_q|cm4|1"
           "bluepill_app|bluepill_f103c8||0" "blackpill_app|blackpill_f411ce||0")
  string(REGEX MATCH "^[^|]+" _name "${_e}")
  _umcub_test(${_name} ${RUN} example "${_e}")
endforeach()
# the Blue Pill example's console on the bootloader's RS485 UART (USART3, DE pin)
_umcub_test(bluepill_app-rs485 ${RUN} example "bluepill_app|bluepill_f103c8||0|boards/bluepill_f103c8/variants/rs485.conf")
_umcub_test(blackpill_app-rs485 ${RUN} example "blackpill_app|blackpill_f411ce||0|boards/blackpill_f411ce/variants/rs485.conf")
_umcub_test(blackpill_app-usart2 ${RUN} example "blackpill_app|blackpill_f411ce||0|boards/blackpill_f411ce/variants/usart2.conf")

_umcub_test(app-library ${RUN} app-library)
_umcub_test(resign ${RUN} resign)
_umcub_test(noboard-app ${RUN} noboard-app)
_umcub_test(no-slots ${RUN} no-slots)
_umcub_test(cmake-args ${RUN} cmake-args)
_umcub_test(layout ${RUN} check layout -- "${UMCUB_PY}" tests/tools/layout_test.py)
_umcub_test(kconfig ${RUN} check kconfig -- "${UMCUB_PY}" tests/tools/kconfig_test.py)
_umcub_test(host-lib ${RUN} check host-lib -- "${UMCUB_PY}" tests/tools/host_lib_test.py)
_umcub_test(host-props ${RUN} check host-props -- "${UMCUB_PY}" tests/tools/property_test.py)
_umcub_test(version ${RUN} check version -- "${UMCUB_PY}" tests/tools/version_test.py)
_umcub_test(pin-check ${RUN} check pin-check -- "${UMCUB_PY}" tests/tools/check_pins_test.py)


# Host tests (real MCUboot on emulated flash, their own CTest project), then
# simulated devices on one bus against the umcub tool and smpmgr.
_umcub_test(host-tests ${RUN} check host-tests --grep "tests passed" -- "${CMAKE_CTEST_COMMAND}" --build-and-test
  "${UMCUB_ROOT}/tests/host" "${CMAKE_BINARY_DIR}/host" --build-generator Ninja
  --test-command "${CMAKE_CTEST_COMMAND}" --output-on-failure)
set_tests_properties(host-tests PROPERTIES FIXTURES_SETUP host)
_umcub_test(link-e2e ${RUN} check link-e2e -- "${UMCUB_PY}" tests/host/link_e2e.py "${CMAKE_BINARY_DIR}/host"
  --python "${UMCUB_PY}")
set_tests_properties(link-e2e PROPERTIES FIXTURES_REQUIRED host)
_umcub_test(host-diff ${RUN} check host-diff -- "${UMCUB_PY}" tests/host/diff_test.py "${CMAKE_BINARY_DIR}/host")
set_tests_properties(host-diff PROPERTIES FIXTURES_REQUIRED host)

list(JOIN _order "\n" _order)
file(WRITE "${CMAKE_BINARY_DIR}/summary_order.txt" "${_order}\n")
