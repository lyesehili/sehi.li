// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Clones} from "@openzeppelin/contracts/proxy/Clones.sol";
import {ERC1155Holder} from "@openzeppelin/contracts/token/ERC1155/utils/ERC1155Holder.sol";
import {DemoDeposit} from "./DemoDeposit.sol";
import {LoanMarketplace} from "./LoanMarketplace.sol";

/// @notice A demo-only smart wallet. Its only action is subscribing to the assigned education loan.
contract AudienceWallet is ERC1155Holder {
    AudienceDemo public immutable demo;

    constructor() {
        demo = AudienceDemo(msg.sender);
    }

    function subscribe(uint256 loanId, uint256 amount) external {
        require(msg.sender == address(demo), "demo only");
        DemoDeposit deposit = demo.deposit();
        LoanMarketplace loans = demo.loans();
        deposit.approve(address(loans), amount);
        loans.subscribe(loanId, amount);
    }
}

/// @notice Isolated testnet deployment of the prototype contracts, with a restricted event relayer.
contract AudienceDemo {
    uint256 public constant UNIT = 1e18;
    uint256 public constant MAX_INVESTORS = 400;
    bytes32 private constant SEED_ID = bytes32(0);

    struct Session {
        bytes32 id;
        uint256 loanId;
        uint64 opensAtBlock;
        uint64 deadline;
        uint32 target;
        uint32 allocation;
        uint32 seeded;
        uint32 funded;
        uint16 investors;
    }

    address public immutable relayer;
    DemoDeposit public immutable deposit;
    LoanMarketplace public immutable loans;
    address public immutable walletImplementation;
    Session public active;
    mapping(bytes32 => bool) public usedSessions;
    mapping(address => bool) public invested;
    uint256 public provisionedCount;

    event SessionOpened(bytes32 indexed sessionId, uint256 indexed loanId);
    event WalletProvisioned(bytes32 indexed sessionId, address indexed wallet, uint256 cash);
    event Investment(
        bytes32 indexed sessionId, address indexed wallet, uint32 amount, bool seeded, uint256 cash, uint256 tokens
    );

    constructor(address relayer_) {
        require(relayer_ != address(0), "relayer required");
        relayer = relayer_;
        deposit = new DemoDeposit(address(this));
        loans = new LoanMarketplace(address(deposit), address(this));
        walletImplementation = address(new AudienceWallet());
        loans.grantRole(loans.BORROWER_ROLE(), address(this));
    }

    modifier onlyRelayer() {
        require(msg.sender == relayer, "relayer only");
        _;
    }

    function open(bytes32 sessionId, uint32 target, uint32 allocation, uint32 seeded) external onlyRelayer {
        require(sessionId != bytes32(0) && !usedSessions[sessionId], "unique session required");
        require(block.chainid != 421614 || target == 20_000, "Sarah loan target");
        require(target > 0 && target <= 100_000 && allocation > 0 && allocation <= target, "invalid limits");
        require(seeded < target && uint256(target - seeded) <= MAX_INVESTORS * allocation, "invalid seed");
        uint64 deadline = uint64(block.timestamp + 6 hours);
        LoanMarketplace.Terms memory terms = LoanMarketplace.Terms({
            principal: uint128(uint256(target) * UNIT),
            couponBps: 0,
            maturity: deadline + 3 * 365 days,
            fundingDeadline: deadline,
            collateralRef: bytes32(0),
            originationFeeBps: 0,
            distributionFeeBps: 0,
            servicingFeeBps: 0
        });

        uint256 loanId = loans.requestLoan(terms);
        loans.approveLoan(loanId, terms);
        loans.acceptTerms(loanId, loans.getLoan(loanId).approvedTermsHash);
        usedSessions[sessionId] = true;
        active = Session(sessionId, loanId, uint64(block.number), deadline, target, allocation, seeded, seeded, 0);
        emit SessionOpened(sessionId, loanId);
        provisionedCount = 0;
        if (seeded > 0) _subscribe(sessionId, _provision(sessionId, SEED_ID, seeded), seeded, true);
    }

    function provision(bytes32 sessionId, bytes32[] calldata investors) external onlyRelayer {
        Session storage session = active;
        require(sessionId != bytes32(0) && sessionId == session.id && block.timestamp < session.deadline, "closed");
        require(investors.length > 0 && investors.length <= 10, "batch size");
        require(provisionedCount + investors.length <= MAX_INVESTORS, "wallet limit");
        for (uint256 i; i < investors.length; ++i) {
            require(investors[i] != SEED_ID, "reserved");
            _provision(sessionId, investors[i], session.allocation);
        }
        provisionedCount += investors.length;
    }

    function invest(bytes32 sessionId, bytes32 investor, uint32 amount) external onlyRelayer {
        Session storage session = active;
        require(sessionId != bytes32(0) && sessionId == session.id && block.timestamp < session.deadline, "closed");
        require(investor != SEED_ID && session.investors < MAX_INVESTORS, "investor limit");
        require(amount > 0 && amount <= session.allocation && amount <= session.target - session.funded, "amount");
        address wallet = walletAddress(sessionId, investor);
        require(wallet.code.length > 0 && !invested[wallet], "wallet unavailable");
        invested[wallet] = true;
        session.funded += amount;
        session.investors += 1;
        _subscribe(sessionId, wallet, amount, false);
    }

    function walletAddress(bytes32 sessionId, bytes32 investor) public view returns (address) {
        return Clones.predictDeterministicAddress(walletImplementation, _salt(sessionId, investor), address(this));
    }

    function _provision(bytes32 sessionId, bytes32 investor, uint32 allocation) private returns (address wallet) {
        // CREATE2 prevents a second mint to the same session wallet.
        wallet = Clones.cloneDeterministic(walletImplementation, _salt(sessionId, investor));
        deposit.mint(wallet, uint256(allocation) * UNIT);
        if (investor != SEED_ID) emit WalletProvisioned(sessionId, wallet, deposit.balanceOf(wallet));
    }

    function _subscribe(bytes32 sessionId, address wallet, uint32 amount, bool seeded) private {
        loans.grantRole(loans.INVESTOR_ROLE(), wallet);
        AudienceWallet(wallet).subscribe(active.loanId, uint256(amount) * UNIT);
        loans.revokeRole(loans.INVESTOR_ROLE(), wallet);
        emit Investment(sessionId, wallet, amount, seeded, deposit.balanceOf(wallet), loans.balanceOf(wallet, active.loanId));
    }

    function _salt(bytes32 sessionId, bytes32 investor) private pure returns (bytes32) {
        return keccak256(abi.encode(sessionId, investor));
    }
}
