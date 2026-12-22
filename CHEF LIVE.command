#!/bin/bash
clear
export PATH="$HOME/chef_bridge/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

echo "====================================================="
echo "   🚀 CHEF ORBITAL TRADING FLOOR — PERMANENT LIVE"
echo "   DOMAIN: https://cheforbital.com"
echo "   ACCOUNT: default:ECN_434602_2 (DYNAMIC ATR RISK)"
echo "====================================================="
read -r -p "Liquid Brokers Email: " LIQUID_USERNAME
read -r -p "Liquid Brokers Password: " LIQUID_PASSWORD
echo ""
read -r -p "Risk % per trade (0.01 = 1%, 0.015 = 1.5%, 0.02 = 2%) [default 0.015]: " RISK_INPUT
CHEF_RISK_PCT=${RISK_INPUT:-0.015}

export LIQUID_USERNAME
export LIQUID_PASSWORD
export LIQUID_ACCOUNT_ID="ECN_434602_2"
export CHEF_RISK_PCT
export LIVE_TRADING_ENABLED="1"

pkill -f "cloudflared tunnel" 2>/dev/null || true
cloudflared tunnel run chef-bridge >/dev/null 2>&1 &

echo ""
echo "====================================================="
echo "📱 PERMANENT IPHONE LINK (PAIR ONCE, NEVER EXPIRES):"
echo "https://savvymagicchef.github.io/chef-orbital/?bridge=https://cheforbital.com"
echo ""
echo "📱 OR OPEN DIRECTLY:"
echo "https://cheforbital.com"
echo "====================================================="
echo ""

open -a Safari ~/chef_bridge/index.html
python3 ~/chef_bridge/chef_autonomous_bot.py
