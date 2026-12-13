# 打包和发布共用同一套文件名。只把校验过的版本号和构建号拼进路径。
release_names() {
  if ! [[ "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && "$2" =~ ^[0-9]+$ ]]; then
    echo "版本号应为三段数字，构建号应为整数。" >&2
    return 1
  fi
  RELEASE_STEM="Starfix-$1-$2"
  UPDATE_ZIP="Starfix-update-$1-$2.zip"
  INSTALL_PKG="安装 $RELEASE_STEM.pkg"
}
