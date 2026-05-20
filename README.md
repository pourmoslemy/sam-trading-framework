# SAM Trading Framework

## ⚠️ Disclaimer
This repository is for research and infrastructure demonstration.
Proprietary trading strategies are NOT included.
Not financial advice.

## 🏗 Architecture
- core/: Event engine and execution framework
- exchanges/: Exchange adapters
- risk/: Risk management components
- strategies/examples/: Public example strategy only
- config/: Environment-based configuration

## 🚀 Installation

```bash
pip install -r requirements.txt
cp .env.example .env
# Edit .env with your credentials
python main.py
```

## 🔒 Security
- All secrets loaded via environment variables
- No credentials stored in repository
- Designed for modular strategy injection

## 📜 License
MIT
