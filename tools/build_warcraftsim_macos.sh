#!/usr/bin/env bash
# Сборка warcraftsim на macOS (ветка macos-wine в ~/Projects/warcraftsim).
# Нужны: brew install mingw-w64 cmake bison; Wine (wine на PATH); python3.12.
set -euo pipefail
W=${WARCRAFTSIM_DIR:-$HOME/Projects/warcraftsim}
cd "$W"
export PATH="/opt/homebrew/opt/bison/bin:$PATH"   # системный bison 2.3 не собирает pjass
git submodule update --init third_party/StormLib third_party/pjass third_party/minhook

# StormLib: родной CMakeLists на macOS собирает framework и падает на "-framework Carbon";
# правим копию, а не подмодуль, и получаем обычную libstorm.dylib
rm -rf build/stormlib build/stormlib-src
cp -R third_party/StormLib build/stormlib-src
sed -i '' -e '/PROPERTIES FRAMEWORK TRUE/d' \
  -e 's/target_link_options(\${LIBRARY_NAME} PRIVATE "-framework Carbon")/target_link_libraries(${LIBRARY_NAME} PRIVATE "-framework Carbon")/' \
  build/stormlib-src/CMakeLists.txt
cmake -S build/stormlib-src -B build/stormlib -DBUILD_SHARED_LIBS=ON -DSTORM_USE_BUNDLED_LIBRARIES=ON \
  -DSTORM_SKIP_INSTALL=ON -DCMAKE_BUILD_TYPE=Release >/dev/null
cmake --build build/stormlib -j 8 >/dev/null
echo "built build/stormlib/libstorm.dylib"

rm -rf build/pjass
cp -R third_party/pjass build/pjass
make -C build/pjass -j 8 pjass >/dev/null 2>&1
echo "built build/pjass/pjass"

make -C shim >/dev/null 2>&1
echo "built build/shim/w3shim.dll, w3launch.exe"

[[ -d .venv ]] || python3.12 -m venv .venv
.venv/bin/pip install -q -e ".[rl,video,dev]"
echo "ok; дальше: положить игру в ~/wc3/legacy-1.29 и запустить .venv/bin/python -m warcraftsim setup"
