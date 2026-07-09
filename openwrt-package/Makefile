include $(TOPDIR)/rules.mk

PKG_NAME:=smart-gateway-edge
PKG_VERSION:=2026.07.03
PKG_RELEASE:=1

PKG_MAINTAINER:=Smart Gateway Edge Team
PKG_LICENSE:=MIT

APP_LAYER_DIR:=$(TOPDIR)/../app-layer

include $(INCLUDE_DIR)/package.mk

define Package/smart-gateway-edge
  SECTION:=net
  CATEGORY:=Network
  TITLE:=Smart Gateway Edge agent, IoT engine and LuCI dashboard
  DEPENDS:=+python3-light +python3-paho-mqtt +python3-sqlite3 +python3-logging +python3-uuid +python3-urllib +luci-base +rpcd +firewall4 +iwinfo +ethtool
endef

define Package/smart-gateway-edge/description
  Application-layer MVP for the 2K0300 router/NAT baseline. It installs the
  board-side edge-agent, IoT data engine, LuCI Smart Gateway Edge status page, and
  whitelist command wrappers. The VM-side OpenClaw adapter remains outside
  this board package.
endef

define Package/smart-gateway-edge/conffiles
/etc/edge-agent/config.json
/etc/edge-agent/iot-engine.json
endef

define Build/Prepare
	mkdir -p $(PKG_BUILD_DIR)
	$(CP) $(APP_LAYER_DIR)/edge_agent $(PKG_BUILD_DIR)/
	$(CP) $(APP_LAYER_DIR)/iot_engine $(PKG_BUILD_DIR)/
	$(CP) $(APP_LAYER_DIR)/config $(PKG_BUILD_DIR)/
	$(CP) $(APP_LAYER_DIR)/openwrt $(PKG_BUILD_DIR)/
	$(CP) $(APP_LAYER_DIR)/luci $(PKG_BUILD_DIR)/
	find $(PKG_BUILD_DIR) -type d -name '__pycache__' -prune -exec rm -rf {} +
	find $(PKG_BUILD_DIR) -type f \( -name '*.pyc' -o -name '*.pyo' -o -name '*.sqlite3' -o -name '*.jsonl' \) -delete
endef

define Build/Compile
endef

define Package/smart-gateway-edge/install
	$(INSTALL_DIR) $(1)/usr/lib/smart-gateway-edge
	$(CP) $(PKG_BUILD_DIR)/edge_agent $(1)/usr/lib/smart-gateway-edge/
	$(CP) $(PKG_BUILD_DIR)/iot_engine $(1)/usr/lib/smart-gateway-edge/

	$(INSTALL_DIR) $(1)/etc/edge-agent
	$(INSTALL_CONF) $(PKG_BUILD_DIR)/config/board-edge-agent.json $(1)/etc/edge-agent/config.json
	$(INSTALL_CONF) $(PKG_BUILD_DIR)/config/iot-engine.example.json $(1)/etc/edge-agent/iot-engine.json

	$(INSTALL_DIR) $(1)/etc/init.d
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/openwrt/edge-agent.init $(1)/etc/init.d/edge-agent
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/openwrt/iot-engine.init $(1)/etc/init.d/iot-engine
	$(SED) 's#/root/app-layer#/usr/lib/smart-gateway-edge#g' $(1)/etc/init.d/edge-agent
	$(SED) 's#/root/app-layer#/usr/lib/smart-gateway-edge#g' $(1)/etc/init.d/iot-engine

	$(INSTALL_DIR) $(1)/usr/libexec
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/openwrt/edge-agent-status $(1)/usr/libexec/edge-agent-status
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/openwrt/edge-agent-command $(1)/usr/libexec/edge-agent-command
	$(INSTALL_BIN) $(PKG_BUILD_DIR)/openwrt/edge-agent-iot-status $(1)/usr/libexec/edge-agent-iot-status
	$(SED) 's#/root/app-layer#/usr/lib/smart-gateway-edge#g' $(1)/usr/libexec/edge-agent-status
	$(SED) 's#/root/app-layer#/usr/lib/smart-gateway-edge#g' $(1)/usr/libexec/edge-agent-command
	$(SED) 's#/root/app-layer#/usr/lib/smart-gateway-edge#g' $(1)/usr/libexec/edge-agent-iot-status

	$(INSTALL_DIR) $(1)/www/luci-static/resources/view/status
	$(INSTALL_DATA) $(PKG_BUILD_DIR)/luci/view/status/edge-agent.js $(1)/www/luci-static/resources/view/status/edge-agent.js
	$(INSTALL_DIR) $(1)/usr/share/luci/menu.d
	$(INSTALL_DATA) $(PKG_BUILD_DIR)/luci/menu.d/luci-app-edge-agent.json $(1)/usr/share/luci/menu.d/luci-app-edge-agent.json
	$(INSTALL_DIR) $(1)/usr/share/rpcd/acl.d
	$(INSTALL_DATA) $(PKG_BUILD_DIR)/luci/acl.d/luci-app-edge-agent.json $(1)/usr/share/rpcd/acl.d/luci-app-edge-agent.json
endef

define Package/smart-gateway-edge/postinst
#!/bin/sh
[ -n "$$IPKG_INSTROOT" ] && exit 0
rm -f /tmp/luci-indexcache /tmp/luci-modulecache/* 2>/dev/null || true
exit 0
endef

define Package/smart-gateway-edge/prerm
#!/bin/sh
[ -n "$$IPKG_INSTROOT" ] && exit 0
/etc/init.d/edge-agent stop 2>/dev/null || true
/etc/init.d/iot-engine stop 2>/dev/null || true
exit 0
endef

$(eval $(call BuildPackage,smart-gateway-edge))
