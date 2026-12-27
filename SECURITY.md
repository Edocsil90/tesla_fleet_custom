# Política de segurança

## Comunicar uma vulnerabilidade

Não abras uma issue pública. Usa a [comunicação privada do GitHub](https://github.com/Edocsil90/tesla_fleet_custom/security/advisories/new), em português ou inglês, e indica:

- a versão da integração e do Home Assistant;
- os passos para reproduzir;
- o impacto que prevês.

Nunca incluas tokens, códigos de autorização, VIN, PIN ou localizações verdadeiros. Dá-nos tempo para publicar uma correção antes de divulgares o problema.

Só a versão mais recente recebe correções de segurança.

## Gerar tokens em segurança

1. Descarrega o `tesla_auth` apenas das [releases oficiais](https://github.com/Edocsil90/tesla_auth/releases/latest).
2. Executa-o num computador de confiança e confirma que a página de login é `auth.tesla.com`.
3. Copia o refresh token com o botão **Copiar** (**Copy** em inglês) e cola-o diretamente no Home Assistant.
4. Limpa a área de transferência. Não guardes o token em ficheiros, notas, conversas ou capturas de ecrã.
5. Não partilhes a saída de `--debug` nem de `--print`.

O refresh token dá acesso à tua conta. Trata-o como a palavra-passe.

## Rotação de credenciais

- O refresh token muda a cada renovação e a integração guarda logo o novo. Não uses o mesmo token noutra aplicação: gera um para cada uma.
- Se suspeitares de uma fuga, muda a palavra-passe da conta Tesla, o que invalida os tokens, e gera novos. Com uma app da Fleet API, revoga também o acesso dela na tua conta Tesla.
- Se perderes a chave privada de um proxy, remove a chave virtual no ecrã do carro.
- Muda o PIN se alguém que o conhecia deixar de precisar dele.

## O que a integração faz

- **TLS:** os certificados são sempre verificados. O certificado CA que indicares só vale para o proxy, nunca para os servidores da Tesla.
- **Sem redirecionamentos:** um redirecionamento poderia enviar o token para outro servidor.
- **Validação:** tipos, limites e tamanho de cada resposta são verificados. Um valor inválido é ignorado.
- **Registo e diagnósticos:** tokens, VIN, PIN e coordenadas são substituídos por `***REDACTED***`.
- **Proxy Bluetooth:** nunca recebe tokens, e só são aceites endereços locais.
- **PIN:** guardado apenas como hash scrypt com sal. Sem PIN, os comandos de acesso físico ficam bloqueados, e cinco erros bloqueiam-nos durante 5 minutos. Cada novo bloqueio dura o dobro, até uma hora.
- **Lista fechada de comandos:** o cliente só consegue enviar os comandos definidos no código.

## O que não consegue proteger

- **Tokens em disco:** o Home Assistant guarda-os em `.storage/core.config_entries` sem cifra. Protege o acesso ao sistema e cifra as cópias de segurança.
- **PIN no histórico:** o Home Assistant regista as chamadas de ações com os seus dados, incluindo o PIN, na base de dados. Para o evitar:

  ```yaml
  recorder:
    exclude:
      event_types:
        - call_service
  ```

- **PIN curto:** protege contra toques acidentais, automações erradas e outros utilizadores do painel. Não protege contra quem tem acesso de administrador ou aos ficheiros.
- **VIN fora da integração:** o `unique_id` das entidades contém o VIN, por isso o registo de entidades e algumas mensagens do próprio Home Assistant podem mostrá-lo.
- **Proxy Bluetooth:** o TeslaBleHttpProxy não tem autenticação. Quem estiver na tua rede pode enviar comandos ao carro sem o PIN. Usa a chave *Charging Manager* se só precisas de controlar o carregamento, e não exponhas a porta à internet.
- **Brokers MQTT:** o TeslaMate publica a localização e o VIN no broker. Usa autenticação e TLS.

## Auditoria automática

Cada push e pull request passa pelos testes, pelo Bandit e pelo Ruff. O Dependabot mantém as ferramentas e as actions atualizadas.
