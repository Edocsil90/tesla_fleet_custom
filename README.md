<img src="custom_components/tesla_fleet_custom/brand/icon.png" alt="" width="96" align="right">

# Tesla Fleet Custom

Integração para o Home Assistant que lê e controla veículos Tesla. Basta um refresh token do [tesla_auth](https://github.com/Edocsil90/tesla_auth): **não precisas de conta de developer na Tesla**.

Segue o mesmo caminho da [alandtse/tesla](https://github.com/alandtse/tesla), mas foi escrita de raiz e não usa bibliotecas de terceiros. O domínio é `tesla_fleet_custom`, por isso as duas podem coexistir.

Precisa do Home Assistant 2026.2 ou mais recente.

> Projeto independente, sem ligação à Tesla, Inc.

## Começar

1. **Instala.** No HACS: menu ⋮ → *Repositórios personalizados* → junta o URL deste repositório com o tipo *Integração* → instala *Tesla Fleet Custom*. Ou copia `custom_components/tesla_fleet_custom` para a pasta `custom_components` da tua configuração. Reinicia o Home Assistant.
2. **Gera o token.** Abre o `tesla_auth` no computador, inicia sessão e copia o refresh token. Gera um só para esta integração.
3. **Configura.** *Definições → Dispositivos e serviços → Adicionar integração → Tesla Fleet Custom → tesla_auth*, e cola o refresh token.

Os sensores ficam logo a funcionar. O token é renovado automaticamente.

## Comandos

| O teu carro | O que precisas |
|---|---|
| Aceita comandos sem assinatura: em geral, Model S e X anteriores a 2021 | Nada |
| Exige comandos assinados: quase todos os outros | Um proxy Bluetooth em casa, sem conta de developer |

Se não sabes qual é o teu, experimenta *Piscar luzes*. Um carro que exige assinatura responde com "só aceita este comando se for assinado".

### Proxy Bluetooth, sem conta de developer

O [TeslaBleHttpProxy](https://github.com/wimaha/TeslaBleHttpProxy) assina os comandos com uma chave tua e envia-os por Bluetooth. Precisa de um equipamento com Bluetooth e Docker, como um Raspberry Pi, a 5 a 10 metros do carro, e de um carro que suporte telemóvel como chave.

1. Instala o TeslaBleHttpProxy 2.5 ou mais recente, seguindo as instruções dele.
2. Abre `http://IP_DO_PROXY:8080/dashboard` e gera uma chave. *Charging Manager* só permite comandos de carregamento; *Owner* permite todos.
3. Com o carro acordado, indica o VIN, envia a chave e confirma com o cartão na consola do carro.
4. No Home Assistant, abre *Configurar* nesta integração e preenche *URL do proxy Bluetooth*, por exemplo `http://192.168.1.20:8080`.

| Por Bluetooth | Sem alternativa por Bluetooth |
|---|---|
| Trancar e destrancar, climatização e temperatura, iniciar e parar carga, limite e corrente de carga, porta de carregamento, frunk e mala, Modo Sentinela, buzina, luzes | Janelas, modos Descongelar, Manter, Cão e Campismo, bancos e volante aquecidos, Modo Valet, proteção contra sobreaquecimento, atualização de software, HomeLink, ligar à distância |

Os comandos da coluna da direita seguem para a Tesla e só resultam em carros que os aceitam sem assinatura. Com o carro longe de casa, os comandos por Bluetooth falham; a leitura continua a funcionar.

O proxy não tem palavra-passe: usa-o só na tua rede local.

### Fleet API, com conta de developer

É opcional. Se tens uma app registada em [developer.tesla.com](https://developer.tesla.com), escolhe *A minha própria app da Fleet API* ao adicionar a integração. Indica a região, o client ID, um refresh token dessa app e o URL do [tesla-http-proxy](https://github.com/teslamotors/vehicle-command). O proxy tem de usar HTTPS, porque recebe o token, e o nome no certificado tem de coincidir com o do URL. A Fleet API é paga por utilização. Os tokens do `tesla_auth` não servem aqui.

## Entidades

| Plataforma | Entidades |
|---|---|
| Sensor | Bateria, autonomia, estado, potência, ritmo, corrente e tensão de carregamento, energia carregada, tempo até carga completa, limite de carga, temperaturas, odómetro, mudança, velocidade, potência, pressão dos 4 pneus, tempo e distância até à chegada, versão do software, última atualização |
| Sensor binário | Online, a dormir, cabo ligado, a carregar, carregamento e partida agendados, travão de estacionamento, utilizador presente, 4 portas |
| Climatização | Ligar, temperatura, modos Descongelar, Manter, Cão e Campismo |
| Fechadura | Portas, trinco da porta de carregamento |
| Cobertura | Frunk, mala, porta de carregamento, janelas, teto de abrir |
| Número | Limite de carga, corrente de carregamento |
| Seleção | Aquecimento e arrefecimento de cada banco, nível do volante, proteção contra sobreaquecimento |
| Atualização | Software do carro, com instalação |
| Interruptor | Carregamento, Modo Sentinela, volante aquecido, Modo Valet, polling |
| Botão | Acordar, buzinar, piscar luzes, atualizar dados |
| Localização | Posição do carro, destino da rota ativa |

- Bancos traseiros, terceira fila, nível do volante e teto de abrir só aparecem se o carro os tiver, e depois da primeira leitura com o carro acordado.
- O travão de estacionamento é deduzido da mudança P, porque a API não o indica diretamente.
- O trinco da porta de carregamento só pode ser aberto. Fecha sozinho com o cabo.
- O Modo Valet usa o PIN de valet definido no ecrã do carro.
- O `unique_id` de cada entidade é `{vin}_{chave}`.

## Sono e consumo da bateria

Pedir os dados de um carro parado impede-o de adormecer. Por isso, em cada ciclo a integração:

1. Lê primeiro o estado (`online`, `asleep` ou `offline`), o que não acorda o carro.
2. Só pede os dados se o carro estiver online.
3. Depois de duas leituras sem atividade, deixa de pedir dados durante a janela de sono.

Conta como atividade conduzir, carregar, ter a climatização ou o Modo Sentinela ligados, ou ter alguém dentro do carro.

| Opção | Valor inicial | Efeito |
|---|---|---|
| Intervalo normal | 600 s | Ciclos com o carro parado ou a dormir |
| Intervalo em condução ou carregamento | 300 s | Ciclos com o carro ativo |
| Janela de sono | 1260 s | Tempo sem pedidos de dados; 0 desativa |
| Acordar no arranque | Não | Acorda o carro quando o Home Assistant inicia |

Um comando acorda o carro se for preciso. Intervalos mais curtos aumentam o risco de a Tesla limitar os pedidos e, na Fleet API, o custo.

## PIN para comandos críticos

Destrancar as portas, abrir o frunk, a mala, as janelas ou o teto de abrir, ligar o carro à distância e acionar o HomeLink exigem um PIN de 4 a 8 dígitos. **Sem PIN definido, estes comandos ficam bloqueados.** Define-o em *Configurar*, nas opções da integração. Cinco PIN errados bloqueiam estes comandos durante 5 minutos, e cada novo bloqueio dura o dobro do anterior, até uma hora.

Ao destrancar, o painel pede o código. As coberturas do Home Assistant não têm campo para código, por isso usa a ação própria:

```yaml
action: lock.unlock
target:
  entity_id: lock.o_teu_tesla_portas
data:
  code: !secret tesla_pin
```

```yaml
action: tesla_fleet_custom.open_with_pin
target:
  entity_id: cover.o_teu_tesla_frunk
data:
  pin: !secret tesla_pin
```

As ações `tesla_fleet_custom.remote_start` e `tesla_fleet_custom.trigger_homelink` recebem o carro em `device_id` e o PIN em `pin`. Trancar e fechar nunca pedem PIN.

## TeslaMate (MQTT)

Se já usas o TeslaMate com a integração MQTT do Home Assistant, ativa *Atualizações em tempo real do TeslaMate* nas opções. As alterações chegam em cerca de um segundo e os pedidos à Tesla passam a um ciclo de 30 minutos, como rede de segurança.

O carro é encontrado pelo tópico `teslamate/cars/<id>/vin`. Se a tua versão do TeslaMate não o publicar, indica o ID do carro nas opções. Com `MQTT_NAMESPACE`, usa o prefixo `teslamate/<namespace>`.

O TeslaMate não publica o Modo Valet, o volante aquecido nem o trinco da porta de carregamento. Esses vêm sempre da API.

## Resolução de problemas

| Sintoma | Causa provável |
|---|---|
| "A Tesla recusou este token" | Gera um token novo no `tesla_auth`. A Tesla também recusa tokens conforme a ligação TLS usada para os renovar; a integração usa a ligação que funciona hoje e tenta a alternativa se falhar |
| "Só aceita este comando se for assinado" | Configura o proxy Bluetooth |
| "Bluetooth: ..." | O carro está fora de alcance, ou a chave é *Charging Manager* e o comando exige *Owner* |
| "O certificado do proxy não é de confiança" | Só na Fleet API: indica o ficheiro do certificado e confirma o nome |
| "A Fleet API não aceita tokens ownerapi" | Escolhe *tesla_auth* no primeiro passo |
| Sem localização na Fleet API | O token não tem o âmbito `vehicle_location` |
| Valores antigos depois de reiniciar | O carro está a dormir; os sensores mostram o último valor conhecido |

Para ativar o registo detalhado:

```yaml
logger:
  logs:
    custom_components.tesla_fleet_custom: debug
```

Tokens, VIN, PIN e coordenadas são ocultados no registo da integração e nos diagnósticos. Lê também o [SECURITY.md](SECURITY.md).

## Recuperação

**O Home Assistant pede nova autenticação.** Gera um refresh token novo no `tesla_auth` e cola-o no pedido. Entidades, histórico, PIN e opções mantêm-se.

**Restauraste uma cópia de segurança.** O token guardado na cópia pode já ter sido substituído. A integração pede então nova autenticação: segue o passo anterior.

**O disco encheu ou falhou.** O registo mostra `Error writing config for core.config_entries`. A integração continua a funcionar com o token novo em memória, mas ele perde-se no próximo reinício. Resolve primeiro o disco e só depois reinicia. Se for pedida nova autenticação, gera outro token.

**Uma atualização causou problemas.** No HACS, volta a transferir a Tesla Fleet Custom, escolhe a versão anterior na lista de versões e reinicia o Home Assistant.

**Esqueceste o PIN.** Define um novo em *Configurar*. Não é preciso o antigo.

## Vir da alandtse/tesla

Podes manter as duas enquanto experimentas, com um refresh token diferente em cada uma. Desliga o interruptor *Polling* numa delas, para que o carro consiga adormecer. As entidades têm nomes novos, por isso é preciso atualizar painéis e automações. Os produtos de energia (Powerwall e painéis solares) não são suportados.

## Desenvolvimento

Com Python 3.14:

```bash
pip install -r .github/requirements-audit.txt paho-mqtt pytest-homeassistant-custom-component==0.13.375 \
  -c https://raw.githubusercontent.com/home-assistant/core/2026.10.4/homeassistant/package_constraints.txt
ruff check . && ruff format --check .
bandit -r custom_components
pytest
```

## Licença

[MIT](LICENSE)
